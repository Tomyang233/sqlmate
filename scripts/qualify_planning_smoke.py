"""按探查路由资格 smoke 口径运行当前 Planning，并核对路由、EX、约束与成本增量。

常规 10 题与历史基线配对，3 道定向题核对必做探查路由与显式口径跳过；
额外统计新语义约束的命中与 token / P95 延迟增量。不写入冻结验收报告。
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import shutil
from pathlib import Path
from typing import Any

from scripts.compare_runs import build_comparison
from scripts.evaluate_planning_pair import RUN_OPTIONS, apply_frozen_fast_model, read_json
from sqlmate.agent.planning.output_labels import OUTPUT_LABEL_MISMATCH
from sqlmate.agent.planning.probe_constraints import PROBE_CONSTRAINT_MISMATCH
from sqlmate.evaluation.runner import evaluate_file
from sqlmate.execution.sandbox import execute_sql
from sqlmate.settings import PROJECT_ROOT, SKIP_DOTENV_ENV, get_settings, load_env_files

SMOKE_DATASET = PROJECT_ROOT / "data/eval/smoke.json"
V5_PLAN = PROJECT_ROOT / "artifacts/runs/v2-planning-retest-v5/retest-plan.json"
BASELINE_SMOKE = PROJECT_ROOT / "artifacts/runs/v2-planning-category-evidence-20261227-160605/smoke"
PREV_SMOKE = PROJECT_ROOT / "artifacts/runs/v2-planning-probe-route-smoke-20261227-163326"

SMOKE_EXPECTED = {
    "q01": [], "q02": [], "q03": [], "q04": [], "q05": [],
    "q06": [], "q07": [], "q08": ["order_activity_date"], "q09": [], "q10": [],
}
DIAGNOSTICS_EXPECTED = {
    "ambiguous_050": ["category_null_policy"],
    "route_category_explicit": [],
    "route_date_explicit": [],
}
HINT_KINDS = {
    OUTPUT_LABEL_MISMATCH, PROBE_CONSTRAINT_MISMATCH,
    "duration_days", "date_output", "time_anchor",
}


def read_items(directory: Path) -> dict[str, dict[str, Any]]:
    rows = [json.loads(line) for line in (directory / "items.jsonl").read_text().splitlines() if line.strip()]
    return {row["sample"]["id"]: row for row in rows}


def audit_row(
    record: dict[str, Any], expected_rules: list[str], baseline: dict[str, Any] | None,
) -> dict[str, Any]:
    traces = [attempt["planning"] for attempt in record["attempts"]]
    first = traces[0]
    plan = first.get("probe_plan", {})
    steps = first["steps"]
    probes = [step for step in steps if step.get("source") == "required_probe"]
    rule_ids = plan.get("rule_ids", [])
    ordered = steps[:len(probes)] == probes
    actual = [step["tool"]["arguments"] for step in probes]
    planned = [{key: probe[key] for key in ("table", "column", "limit")} for probe in plan.get("required", [])]
    routed = (
        rule_ids == expected_rules and ordered and actual == planned
        and all(step["tool"]["dispatched"] and step["tool"]["status"] in {"ok", "empty"} for step in probes)
        and (bool(expected_rules) == bool(probes))
    )
    all_probes = [
        step["tool"]["arguments"] for trace in traces for step in trace["steps"]
        if step.get("source") == "required_probe" and step["tool"]["dispatched"]
    ]
    routed &= len(all_probes) <= 3 and len({(p["table"], p["column"]) for p in all_probes}) == len(all_probes)
    routed &= bool(expected_rules) or not all_probes
    final_turn = record["clarify"]["final_turn"]
    gold_hash = record["gold"]["result_hash"]
    return {
        "id": record["sample"]["id"], "expected_rules": expected_rules, "actual_rules": rule_ids,
        "required_probes": all_probes, "route_ok": routed, "final_turn": final_turn,
        "execution_ok": record["attempts"][final_turn - 1]["execution_ok"],
        "first_ex": record["attempts"][0]["ex"], "final_ex": record["final"]["ex"],
        "baseline_ex": baseline["final"]["ex"] if baseline else None,
        "gold_matches_baseline": (
            bool(gold_hash) and gold_hash == baseline["gold"]["result_hash"] if baseline else None
        ),
        "stops": [trace["terminal"]["reason"] for trace in traces],
    }


def hint_stats(directory: Path) -> dict[str, Any]:
    kinds = collections.Counter()
    statuses = collections.Counter()
    for line in (directory / "items.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        for attempt in record["attempts"]:
            for step in (attempt.get("planning") or {}).get("steps") or []:
                statuses[step["status"]] += 1
                kind = step.get("repair_hint_kind")
                if kind in HINT_KINDS:
                    kinds[kind] += 1
    return {"repair_hint_kinds": dict(kinds), "step_statuses": dict(statuses)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--env-file", action="append", type=Path, default=[])
    args = parser.parse_args()
    try:
        load_env_files(args.env_file)
        os.environ[SKIP_DOTENV_ENV] = "1"
        os.environ["LANGCHAIN_OPENAI_TCP_KEEPALIVE"] = "0"
        os.environ.setdefault("SQLMATE_MODEL_HTTP_PACING", "1")
        os.environ.setdefault("LLM_HTTP_RPM", "20")
        apply_frozen_fast_model(read_json(V5_PLAN))
        settings = get_settings()
        if not settings.llm_api_key.get_secret_value():
            raise ValueError("请显式注入 LLM_API_KEY")
        if not execute_sql("SELECT 1").ok:
            raise ValueError("业务库只读探测失败")
        existing = args.directory / "qualification-summary.json"
        if existing.exists():
            prior = json.loads(existing.read_text(encoding="utf-8"))
            if prior.get("route_ok") == prior.get("route_total") and not prior.get("failed"):
                raise ValueError("目标目录已有通过的资格 smoke 结果，请换目录")
        if args.directory.exists():
            shutil.rmtree(args.directory)
        args.directory.mkdir(parents=True)
        os.environ["SQLMATE_MODEL_HTTP_TRACE"] = str(args.directory / "model-http.jsonl")
        diagnostics = args.directory / "diagnostic-samples.json"
        diagnostics.write_text(
            (PREV_SMOKE / "diagnostic-samples.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        evaluate_file(
            SMOKE_DATASET, stage="v2-planning-smoke", save=True, run_dir=args.directory / "smoke",
            planning=True, **RUN_OPTIONS,
        )
        evaluate_file(
            diagnostics, stage="v2-planning-diagnostic", save=True, run_dir=args.directory / "diagnostics",
            planning=True, **RUN_OPTIONS,
        )
        references = read_items(BASELINE_SMOKE)
        rows = []
        for folder, _key, expected in (
            ("smoke", "smoke", SMOKE_EXPECTED),
            ("diagnostics", "diagnostics_first_turn", DIAGNOSTICS_EXPECTED),
        ):
            actual = read_items(args.directory / folder)
            if actual.keys() != expected.keys():
                raise SystemExit(f"{folder} 的逐题产物与固定的题单不一致")
            for sample_id, rules in expected.items():
                rows.append(audit_row(actual[sample_id], rules, references.get(sample_id) if folder == "smoke" else None))
        (args.directory / "probe-audit.jsonl").write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8",
        )
        (args.directory / "comparison.md").write_text(
            build_comparison(BASELINE_SMOKE, args.directory / "smoke") + "\n", encoding="utf-8",
        )
        cur = read_json(args.directory / "smoke/summary.json")
        base = read_json(BASELINE_SMOKE / "summary.json")
        delta = {
            "token_growth": round(cur["tokens"]["total_tokens"] / base["tokens"]["total_tokens"] - 1, 4),
            "p95_wall_growth": round(cur["p95_latency_s"] / base["p95_latency_s"] - 1, 4),
        }
        summary = {
            "route_ok": sum(1 for row in rows if row["route_ok"]),
            "route_total": len(rows),
            "smoke_ex": [cur["ex"], cur["total"]],
            "smoke_execution": [cur["execution_ok"], cur["total"]],
            "diagnostics_ex": [sum(1 for row in rows if row["id"] in DIAGNOSTICS_EXPECTED and row["final_ex"]), 3],
            "smoke_hints": hint_stats(args.directory / "smoke"),
            "diagnostics_hints": hint_stats(args.directory / "diagnostics"),
            "cost_delta": delta,
            "failed": [
                row["id"] for row in rows if not (
                    row["route_ok"] and row["execution_ok"] and row["final_ex"] is True
                    and row["gold_matches_baseline"] is not False
                )
            ],
        }
        (args.directory / "qualification-summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"资格 smoke 未完成：{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
