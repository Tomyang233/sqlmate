"""Summarize cadence from the chronological model HTTP trace."""
from __future__ import annotations

import argparse
import json
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from statistics import median
from typing import Any


def summarize(events: Iterable[dict[str, Any]], slow_s: float = 10.0) -> dict[str, Any]:
    requests = defaultdict(dict)
    for event in events:
        key = (event["session"], event["request"])
        requests[key][event["event"]] = event

    starts = sorted(
        (parts["start"] for parts in requests.values() if "start" in parts),
        key=lambda start: (start["session"], start["monotonic_ns"], start["request"]),
    )
    history = defaultdict(list)
    rows = []
    for start in starts:
        parts = requests[(start["session"], start["request"])]
        headers = parts.get("headers", {})
        finish = parts.get("finish", {})
        error = parts.get("error", {})
        status = headers.get("status")
        now = start["monotonic_ns"]
        previous = history[(start["session"], start["gateway"])]
        spans = {
            f"previous_{count}_starts_s": (now - previous[-count]) / 1e9
            if len(previous) >= count else None
            for count in (5, 10)
        }
        previous.append(now)
        rolling_60s = len(previous) - bisect_right(previous, now - 60_000_000_000)
        end = error or (finish if finish.get("body_complete") else headers)
        elapsed = (end["monotonic_ns"] - now) / 1e9 if end else None
        rows.append({
            **{key: start[key] for key in (
                "session", "request", "unix_ns", "gateway", "stage", "sample_id", "phase", "sdk_retry",
            )},
            **spans, "elapsed_s": elapsed,
            "headers_s": (headers["monotonic_ns"] - now) / 1e9 if headers else None,
            "body_complete": bool(finish.get("body_complete")),
            "status": status, "retry_after": headers.get("retry_after"),
            "retry_after_ms": headers.get("retry_after_ms"),
            "pacing_wait_s": start.get("pacing_wait_s"),
            "pacing_cooldown_s": headers.get("pacing_cooldown_s"),
            "pacing_rpm": start.get("pacing_rpm"), "rolling_60s_requests": rolling_60s,
            "error_type": error.get("error_type"), "usage": finish.get("usage"),
        })

    def cadence(group: list[dict[str, Any]]) -> dict[str, Any]:
        summary = {}
        for count in (5, 10):
            key = f"previous_{count}_starts_s"
            spans = [row[key] for row in group if row[key] is not None]
            summary[key] = {"n": len(spans), "median": median(spans) if spans else None}
        return summary

    def compare(group: list[dict[str, Any]]) -> dict[str, Any]:
        slow = [row for row in group if row["elapsed_s"] is not None and row["elapsed_s"] >= slow_s]
        quick = [
            row for row in group
            if row["body_complete"] and row["status"] == 200 and row["elapsed_s"] < slow_s
        ]
        return {
            "slow": {"n": len(slow), "cadence": cadence(slow)},
            "quick_successes": {"n": len(quick), "cadence": cadence(quick)},
        }

    by_phase = defaultdict(list)
    for row in rows:
        by_phase[row["phase"] or "unlabelled"].append(row)

    pacing_waits = [row["pacing_wait_s"] for row in rows if row["pacing_wait_s"] is not None]
    return {
        "requests": len(rows),
        "sessions": len({row["session"] for row in rows}),
        "by_phase": {phase: len(group) for phase, group in by_phase.items()},
        "cadence_by_phase": {phase: compare(group) for phase, group in by_phase.items()},
        "sdk_retries": sum((row["sdk_retry"] or 0) > 0 for row in rows),
        "http_429": sum(row["status"] == 429 for row in rows),
        "paced_requests": len(pacing_waits),
        "pacing_wait_s": sum(pacing_waits),
        "max_rolling_60s_requests": max((row["rolling_60s_requests"] for row in rows), default=0),
        "without_observed_end": sum(row["elapsed_s"] is None for row in rows),
        "slow_threshold_s": slow_s,
        **compare(rows),
        "requests_in_start_order": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--slow-s", type=float, default=10.0)
    args = parser.parse_args()
    with args.trace.open(encoding="utf-8") as source:
        report = summarize((json.loads(line) for line in source if line.strip()), args.slow_s)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
