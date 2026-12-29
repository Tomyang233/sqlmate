"""对 v5 的语义对转错与错转对做小样本诊断回放，确认约束命中与修订有效。

只跑 Planning 臂，对照沿用 v5 已冻结的 control 臂结果；不写入冻结计划的验收报告。
所有规则均来自通用业务口径，脚本只引用样本 ID 选取诊断子集与对齐基线，不把 ID 写进判定逻辑。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path
from typing import Any

from scripts.evaluate_planning_pair import DATASET, RUN_OPTIONS, apply_frozen_fast_model, read_json
from sqlmate.agent.planning.output_labels import OUTPUT_LABEL_MISMATCH
from sqlmate.agent.planning.probe_constraints import PROBE_CONSTRAINT_MISMATCH
from sqlmate.evaluation.runner import evaluate_file
from sqlmate.execution.sandbox import execute_sql
from sqlmate.settings import PROJECT_ROOT, SKIP_DOTENV_ENV, get_settings, load_env_files

V5_PAIRS = PROJECT_ROOT / "artifacts/runs/v2-planning-retest-v5/planning-pairs.jsonl"
V5_PLAN = PROJECT_ROOT / "artifacts/runs/v2-planning-retest-v5/retest-plan.json"

# v5 的 9 题语义对转错 + 2 题错转对（保住不引入新退化）
REGRESSED = (
    "clear_009", "ambiguous_001", "ambiguous_002", "clear_030", "clear_092",
    "clear_101", "clear_106", "ambiguous_035", "edge_015",
)
FIXED = ("edge_002", "clear_097")
DIAG_IDS = REGRESSED + FIXED


def summarize(record: dict[str, Any], baseline: dict[str, Any]) -> dict[str, Any]:
    attempts = record["attempts"]
    steps = [step for attempt in attempts for step in (attempt.get("planning") or {}).get("steps") or []]
    hints = [
        step["repair_hint_kind"] for step in steps
        if step.get("repair_hint_kind") in {
            OUTPUT_LABEL_MISMATCH, PROBE_CONSTRAINT_MISMATCH, "duration_days",
            "date_output", "time_anchor",
        }
    ]
    stops = [(attempt.get("planning") or {}).get("terminal", {}).get("reason") for attempt in attempts]
    tokens = sum(
        (attempt.get("tokens") or {}).get("total_tokens") or 0 for attempt in attempts
    )
    v5_plan = baseline["planning"]
    return {
        "id": record["sample"]["id"],
        "group": "regressed_in_v5" if record["sample"]["id"] in REGRESSED else "fixed_in_v5",
        "v5_planning_ex": v5_plan["ex"],
        "diag_ex": record["final"]["ex"],
        "diag_execution_ok": attempts[-1]["execution_ok"],
        "repair_hint_kinds": hints,
        "constraint_hit": any(step.get("status") == PROBE_CONSTRAINT_MISMATCH for step in steps),
        "label_hit": any(step.get("status") == OUTPUT_LABEL_MISMATCH for step in steps),
        "revisions": (attempts[-1].get("planning") or {}).get("terminal", {}).get("budget", {}).get("revisions"),
        "stops": stops,
        "tokens": tokens,
        "wall_s": round(sum(attempt.get("latency_s") or 0 for attempt in attempts), 2),
        "v5_sql": (v5_plan.get("sql") or "").replace("\n", " "),
        "diag_sql": (record["final"].get("sql") or "").replace("\n", " "),
    }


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
        os.environ.setdefault("SQLMATE_MODEL_HTTP_TRACE", str(args.directory / "model-http.jsonl"))
        v5_plan = read_json(V5_PLAN)
        apply_frozen_fast_model(v5_plan)
        settings = get_settings()
        if not settings.llm_api_key.get_secret_value():
            raise ValueError("请显式注入 LLM_API_KEY")
        if not execute_sql("SELECT 1").ok:
            raise ValueError("业务库只读探测失败")
        baseline = {
            row["id"]: row for row in map(json.loads, V5_PAIRS.read_text(encoding="utf-8").splitlines())
        }
        if args.directory.exists():
            shutil.rmtree(args.directory)
        args.directory.mkdir(parents=True)
        evaluate_file(
            DATASET, split="dev", stage="v2-planning-diagnostic", save=True, run_dir=args.directory,
            planning=True, sample_ids=list(DIAG_IDS), **RUN_OPTIONS,
        )
        with (args.directory / "items.jsonl").open(encoding="utf-8") as handle:
            rows = [summarize(record, baseline[record["sample"]["id"]]) for record in map(json.loads, handle)]
        (args.directory / "diagnostic-summary.json").write_text(
            json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        repaired = [r["id"] for r in rows if r["group"] == "regressed_in_v5" and r["diag_ex"]]
        still_wrong = [r["id"] for r in rows if r["group"] == "regressed_in_v5" and not r["diag_ex"]]
        new_regressions = [r["id"] for r in rows if r["group"] == "fixed_in_v5" and not r["diag_ex"]]
        hit = [r["id"] for r in rows if r["constraint_hit"] or r["label_hit"]]
        report = {
            "sample_count": len(rows),
            "repaired": repaired,
            "still_wrong": still_wrong,
            "new_regressions": new_regressions,
            "constraint_or_label_hit": hit,
            "constraint_hit_and_repaired": [
                r["id"] for r in rows if (r["constraint_hit"] or r["label_hit"]) and r["diag_ex"]
            ],
        }
        (args.directory / "diagnostic-report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"诊断回放未完成：{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
