"""Recompute v2-vllm request metrics or replay the local arm with GPU sampling."""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median, quantiles
from threading import Event
from time import monotonic

from .run_vllm_workload import load_snapshot, run

GPU_QUERY = (
    "nvidia-smi", "--query-gpu=index,uuid,memory.used",
    "--format=csv,noheader,nounits",
)
SAMPLE_INTERVAL_S = 0.2


def events(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def windows(rows: list[dict], width: int, repetitions: int) -> list[tuple[float, float]]:
    result = []
    for repetition in range(1, repetitions + 1):
        block = [row for row in rows if (row["concurrency"], row["repetition"]) == (width, repetition)]
        start, end = [row["monotonic_s"] for row in block if row["event"] in ("measurement_start", "measurement_end")]
        if start >= end:
            raise ValueError("Invalid measurement window")
        result.append((start, end))
    return result


def report(path: Path) -> dict:
    result: dict = {
        "stage": "v2-vllm", "source": str(path), "arms": {},
        "peak_memory_mib": {"local": None, "gateway": None},
    }
    for arm in ("local", "gateway"):
        meta = json.loads((path / arm / "run.json").read_text(encoding="utf-8"))
        rows = events(path / arm / "events.jsonl")
        plan = meta["snapshot"]
        repetitions = plan["load"]["repetitions"]
        result["arms"][arm] = {}
        for width in plan["load"]["concurrency"]:
            limits = windows(rows, width, repetitions)
            measured = [row for row in rows if row["event"] == "measured" and row["concurrency"] == width]
            for repetition, (start, end) in enumerate(limits, 1):
                block = [row for row in measured if row["repetition"] == repetition]
                if [row["sample_id"] for row in block] != [case["id"] for case in plan["measured"]]:
                    raise ValueError(f"Incomplete or misordered block: {arm}, {repetition=}, {width=}")
                if not all(start <= row["dispatch_monotonic_s"] <= row["return_monotonic_s"] <= end for row in block):
                    raise ValueError(f"Request falls outside the measurement window: {arm}, {repetition=}, {width=}")
            success = [row for row in measured if row["status"] == "ok"]
            failed = [row for row in measured if row["status"] != "ok"]
            timeouts = sum(row["status"] == "timeout" for row in failed)
            duration = sum(end - start for start, end in limits)
            ttft = [row["ttft_s"] for row in success]
            e2e = [row["finish_signal_s"] for row in success]
            result["arms"][arm][width] = {
                "requests": len(measured),
                "successes": len(success),
                "timeouts": timeouts,
                "other_errors": len(failed) - timeouts,
                "non_success": failed,
                "window_seconds": duration,
                "successful_qps": len(success) / duration,
                "latency_n": len(success),
                "ttft_p50_s": median(ttft) if ttft else None,
                "ttft_p95_s": quantiles(ttft, n=100, method="inclusive")[94] if len(ttft) > 1 else next(iter(ttft), None),
                "e2e_p95_s": quantiles(e2e, n=100, method="inclusive")[94] if len(e2e) > 1 else next(iter(e2e), None),
            }
    return result


def collect_gpu(stop: Event, path: Path) -> None:
    with path.open("x", encoding="utf-8", newline="", buffering=1) as output:
        writer = csv.writer(output)
        writer.writerow(("query_start_s", "query_end_s", "gpu_index", "gpu_uuid", "memory_used_mib"))
        while not stop.is_set():
            start = monotonic()
            query = subprocess.run(GPU_QUERY, capture_output=True, text=True, check=True, timeout=5)
            end = monotonic()
            for index, uuid, used in csv.reader(query.stdout.splitlines(), skipinitialspace=True):
                writer.writerow((start, end, int(index), uuid, int(used)))
            stop.wait(max(0.0, SAMPLE_INTERVAL_S - (end - start)))


def sample_local(path: Path) -> int:
    config, digest = load_snapshot()
    path.mkdir(parents=True, exist_ok=False)
    subprocess.run(GPU_QUERY, check=True, timeout=5)
    samples = path / "gpu-memory.csv"
    stop = Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        sampler = pool.submit(collect_gpu, stop, samples)
        try:
            code = run(config, "local", path / "local", digest)
        finally:
            stop.set()
        sampler.result()
    if code != 0:
        return code

    rows = events(path / "local/events.jsonl")
    with samples.open(encoding="utf-8", newline="") as source:
        gpu_rows = list(csv.DictReader(source))
    load = config["load"]
    summary = []
    for width in load["concurrency"]:
        for rep, (start, end) in enumerate(windows(rows, width, load["repetitions"]), 1):
            for gpu in sorted({(row["gpu_index"], row["gpu_uuid"]) for row in gpu_rows}):
                usage = [
                    int(row["memory_used_mib"]) for row in gpu_rows
                    if (row["gpu_index"], row["gpu_uuid"]) == gpu
                    and start <= float(row["query_start_s"]) <= float(row["query_end_s"]) <= end
                ]
                summary.append({
                    "concurrency": width, "repetition": rep, "gpu_index": int(gpu[0]),
                    "gpu_uuid": gpu[1], "samples": len(usage), "peak_memory_mib": max(usage, default=None),
                })
    peaks = []
    for width in load["concurrency"]:
        for index, uuid in sorted({(row["gpu_index"], row["gpu_uuid"]) for row in summary}):
            blocks = [row for row in summary if (row["concurrency"], row["gpu_index"], row["gpu_uuid"]) == (width, index, uuid)]
            peaks.append({
                "concurrency": width, "gpu_index": index, "gpu_uuid": uuid,
                "samples": sum(row["samples"] for row in blocks),
                "peak_memory_mib": max((row["peak_memory_mib"] for row in blocks), default=None)
                if all(row["samples"] for row in blocks) else None,
            })
    (path / "gpu-memory-summary.json").write_text(json.dumps({
        "stage": "v2-vllm", "snapshot_sha256": digest, "target_interval_s": SAMPLE_INTERVAL_S,
        "scope": "whole device", "windows": summary, "peaks_by_concurrency": peaks,
    }, indent=2) + "\n", encoding="utf-8")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("report", "sample-local"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.mode == "sample-local":
        return sample_local(args.path)
    print(json.dumps(report(args.path), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
