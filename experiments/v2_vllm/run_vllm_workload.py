"""Check or replay the frozen v2.4.2 service workload."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path
from time import monotonic, sleep

import httpx

from .probe_model_stream import probe
from sqlmate.llm import create_chat_model
from sqlmate.model_pacing import PACING_ENV
from sqlmate.observability.model_http import TRACE_ENV
from sqlmate.settings import Settings

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = Path(__file__).with_name("v2-vllm-dev-v1.json")
SNAPSHOT_SHA256 = "0cae4d58afa20d0396f6eb95e4350b1b8e0905caba6ef6605c2f26476c26c363"


def load_snapshot() -> tuple[dict, str]:
    raw = SNAPSHOT.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != SNAPSHOT_SHA256:
        raise ValueError("Frozen workload checksum mismatch")
    config = json.loads(raw)
    load = config["load"]
    rows = config["warmup"] + config["measured"]
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Duplicate request IDs in the snapshot")
    if len(rows) > load["gateway_rpm_limit"] or load["quiet_s"] <= 60:
        raise ValueError("Load blocks exceed the rolling gateway request budget")
    if any(width < 1 or len(config["measured"]) % width for width in load["concurrency"]):
        raise ValueError("Measured requests must divide into complete concurrency waves")
    return config, digest


def messages(config: dict, row: dict) -> list[tuple[str, str]]:
    template = config["messages"]
    return [("system", template["system"]), ("user", template["user_prefix"] + row["question"])]


def check_source(config: dict) -> None:
    from sqlmate.agent.generate import SYSTEM_PROMPT, build_user_prompt

    source = (ROOT / config["source"]).read_bytes()
    if hashlib.sha256(source).hexdigest() != config["source_sha256"]:
        raise ValueError("dev snapshot SHA-256 has changed")
    cases = {row["id"]: row for row in json.loads(source)}
    for row in config["warmup"] + config["measured"]:
        case = cases[row["id"]]
        if case["split"] != "dev" or case.get("scope") != "global":
            raise ValueError(f"Request is outside the dev global scope: {row['id']}")
        if (row["category"], row["question"]) != (case["category"], case["question"]):
            raise ValueError(f"Frozen request differs from the dev source: {row['id']}")
        expected = [("system", SYSTEM_PROMPT), ("user", build_user_prompt(case["question"]))]
        if messages(config, row) != expected:
            raise ValueError(f"Current prompt factory differs from frozen messages: {row['id']}")


def local_input_counts(config: dict, output: Path) -> None:
    arm = config["arms"]["local"]
    endpoint = arm["base_url"].removesuffix("/v1") + "/tokenize"
    counts = {}
    with httpx.Client(timeout=config["generation"]["timeout_s"], trust_env=False) as client:
        for row in config["warmup"] + config["measured"]:
            response = client.post(endpoint, json={
                "model": arm["model"],
                "messages": [{"role": role, "content": content} for role, content in messages(config, row)],
                "add_generation_prompt": True,
            })
            response.raise_for_status()
            counts[row["id"]] = response.json()["count"]
    output.write_text(json.dumps({
        "source": endpoint,
        "by_id": counts,
        "warmup_sorted": sorted(counts[row["id"]] for row in config["warmup"]),
        "measured_sorted": sorted(counts[row["id"]] for row in config["measured"]),
    }, indent=2) + "\n")
    if max(counts.values()) + config["generation"]["max_tokens"] > arm["context_limit"]:
        raise ValueError("A frozen request plus the output cap exceeds the local context limit")


def run(config: dict, arm_name: str, out: Path, digest: str) -> int:
    arm = config["arms"][arm_name]
    generation = config["generation"]
    api_key = "local" if arm_name == "local" else os.environ.get("LLM_API_KEY")
    if not api_key:
        raise ValueError("Set LLM_API_KEY in the process environment for the school gateway")
    if arm_name == "gateway" and os.environ.get("LLM_BASE_URL", arm["base_url"]).rstrip("/") != arm["base_url"]:
        raise ValueError("LLM_BASE_URL differs from the frozen gateway endpoint")
    for variable in (PACING_ENV, TRACE_ENV):
        os.environ.pop(variable, None)

    settings = Settings(
        _env_file=None,
        llm_base_url=arm["base_url"],
        llm_api_key=api_key,
        llm_thinking_style=arm["thinking_style"],
        llm_temperature=generation["temperature"],
        llm_seed=generation["seed"],
        llm_max_tokens=generation["max_tokens"],
        llm_max_retries=generation["max_retries"],
        llm_timeout=generation["timeout_s"],
    )
    model = create_chat_model(settings=settings, model=arm["model"], streaming=True, enable_thinking=False)
    out.mkdir(parents=True)
    print(f"Recording {arm_name} in {out}", flush=True)
    (out / "run.json").write_text(json.dumps({
        "stage": "v2-vllm",
        "arm": arm_name,
        "snapshot_sha256": digest,
        "snapshot": config,
        "lockfile_sha256": hashlib.sha256((ROOT / "uv.lock").read_bytes()).hexdigest(),
        "python": platform.python_version(),
        "proxy_configured": any(os.environ.get(key) for key in (
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
        )),
        "client_versions": {name: version(name) for name in ("langchain-openai", "openai", "httpx")},
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if arm_name == "local":
        local_input_counts(config, out / "local-input-tokens.json")

    def send(row: dict) -> dict:
        started = monotonic()
        result = probe(
            settings, model_id=arm["model"], model=model,
            prompt=messages(config, row), stream_usage=generation["stream_usage"],
        )
        return {
            "sample_id": row["id"],
            "dispatch_monotonic_s": started,
            "return_monotonic_s": monotonic(),
            **result,
        }

    load = config["load"]
    measured = {width: [] for width in load["concurrency"]}
    with (out / "events.jsonl").open("x", encoding="utf-8", buffering=1) as output:
        for repetition in range(1, load["repetitions"] + 1):
            for width in load["concurrency"]:
                sleep(load["quiet_s"])
                block = {"repetition": repetition, "concurrency": width}
                print(f"Repetition {repetition}, concurrency {width}", flush=True)

                def record(event: str, **fields: object) -> None:
                    output.write(json.dumps({"event": event, **block, **fields}, ensure_ascii=False) + "\n")

                for sequence, row in enumerate(config["warmup"], 1):
                    request = send(row)
                    record("warmup", sequence=sequence, **request)
                    if request.get("http_status") == 429:
                        record("aborted", cause="http_429")
                        return 1

                with ThreadPoolExecutor(max_workers=width) as pool:
                    record("measurement_start", monotonic_s=monotonic())
                    for offset in range(0, len(config["measured"]), width):
                        wave = config["measured"][offset:offset + width]
                        pending = [pool.submit(send, row) for row in wave]
                        throttled = False
                        for sequence, future in enumerate(pending, offset + 1):
                            request = future.result()
                            record("measured", sequence=sequence, wave=offset // width + 1, **request)
                            measured[width].append(request)
                            throttled |= request.get("http_status") == 429
                        if throttled:
                            record("aborted", cause="http_429", monotonic_s=monotonic())
                            return 1
                    record("measurement_end", monotonic_s=monotonic())
    usage = {}
    for width, requests in measured.items():
        valid = [row for row in requests if row["status"] == "ok"]
        usage[width] = {"requests": len(requests), "successful": len(valid)}
        for key in ("input_tokens", "output_tokens"):
            observed = sorted(row[key] for row in valid if row[key] is not None)
            usage[width][key] = {"sorted": observed, "missing": len(valid) - len(observed)}
    (out / "usage-summary.json").write_text(json.dumps(usage, indent=2) + "\n")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check", "local", "gateway"))
    parser.add_argument("--output", type=Path, help="Run directory shared by the two arms.")
    args = parser.parse_args()
    config, digest = load_snapshot()
    if args.mode == "check":
        check_source(config)
        print(f"{digest}  {SNAPSHOT.relative_to(ROOT)}")
        print(f"Warmup: {len(config['warmup'])}, measured: {len(config['measured'])}, load: {config['load']}")
        return 0
    if args.output is None:
        parser.error("--output is required for replay")
    return run(config, args.mode, args.output / args.mode, digest)


if __name__ == "__main__":
    raise SystemExit(main())
