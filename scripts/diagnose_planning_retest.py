"""运行指定的规划诊断题，输出已触发的分支及终态。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from scripts.evaluate_planning_pair import (
    DATASET, PLAN, RUN_OPTIONS, apply_frozen_fast_model, read_json, verify_frozen_inputs,
)
from sqlmate.evaluation.clarify.user_simulator import OUTCOME_UNMAPPED, OUTCOME_WRONG_SLOT
from sqlmate.agent.planning.loop import PlanningLimits
from sqlmate.evaluation.runner import evaluate_file
from sqlmate.execution.sandbox import execute_sql
from sqlmate.settings import SKIP_DOTENV_ENV, get_settings, load_env_files

IDS = ("ambiguous_016", "ambiguous_017", "clear_106")
CLEAR_106_MERGED_YEARS_QUESTION = (
    "把我在2017年和2018年下的订单合在一起统计。已签收的订单中，提前到、准时到和晚到的各有多少笔？"
    "只按配送类别统计，不按年份分组。按签收日期与预计送达日期比较，同一天就算准时，不比较当天的具体时刻。"
    "缺少任一时间的订单不算，按提前、准时、晚到的顺序列出，没有订单的类别不显示。"
)


def diagnostic(record: dict[str, Any]) -> dict[str, Any]:
    attempts = record["attempts"]
    traces = [attempt["planning"] for attempt in attempts]
    steps = [step for trace in traces for step in trace["steps"]]
    trials = [
        step for step in steps
        if step.get("tool", {}).get("dispatched") and step["tool"]["name"] == "try_sql"
    ]
    first_trial = trials[0] if trials else None
    final_turn = record["clarify"]["final_turn"]
    return {
        "id": record["sample"]["id"],
        "oracle": record["clarify"]["oracle_outcome"],
        "abstention_recovery": (
            len(attempts) == 2 and record["clarify"]["oracle_outcome"] in {OUTCOME_WRONG_SLOT, OUTCOME_UNMAPPED}
        ),
        "repeated_failure_intercepted": any(
            step["status"] == "repeated_failed_candidate" and not step["tool"]["dispatched"]
            for step in steps
        ),
        "first_action": steps[0]["action"] if steps else None,
        "pre_candidate_tools": [
            step["tool"]["name"] for step in (steps[:steps.index(first_trial)] if first_trial else steps)
            if step.get("tool", {}).get("dispatched")
        ],
        "first_candidate_sql": first_trial.get("candidate_sql") if first_trial else None,
        "first_candidate_status": first_trial["tool"]["status"] if first_trial else None,
        "first_candidate_rows": first_trial["tool"]["summary"].get("row_count") if first_trial else None,
        "candidate_statuses": [step["status"] for step in trials],
        "trial_error_codes": [step["tool"].get("error_code") for step in trials],
        "repair_hint_kinds": [step["repair_hint_kind"] for step in trials if "repair_hint_kind" in step],
        "revisions": traces[-1]["terminal"]["budget"]["revisions"],
        "model_errors": [
            step.get("model_error_category", "unknown") for step in steps if step["status"] == "model_error"
        ],
        "stops": [trace["terminal"]["reason"] for trace in traces],
        "first_turn_ex": attempts[0]["ex"],
        "final_turn": final_turn,
        "execution_ok": attempts[final_turn - 1]["execution_ok"],
        "ex": record["final"]["ex"],
        "budget": traces[-1]["terminal"]["budget"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument(
        "--sample-id", choices=(
            *IDS, "ambiguous_013", "ambiguous_034", "ambiguous_050",
            "clear_001", "clear_006", "clear_029", "clear_097", "clear_099",
        ),
        help="仅运行指定诊断题",
    )
    parser.add_argument(
        "--clear-106-merged-years", action="store_true",
        help="使用明确合并两年订单的 clear_106 题干，仅用于单题诊断",
    )
    parser.add_argument("--env-file", action="append", type=Path, default=[])
    args = parser.parse_args()
    if args.clear_106_merged_years and args.sample_id != "clear_106":
        parser.error("--clear-106-merged-years 需要 --sample-id clear_106")
    try:
        load_env_files(args.env_file)
        os.environ[SKIP_DOTENV_ENV] = "1"
        plan = read_json(PLAN)
        verify_frozen_inputs(plan)
        apply_frozen_fast_model(plan)
        settings = get_settings()
        if not settings.llm_api_key.get_secret_value():
            raise ValueError("请显式注入 LLM_API_KEY")
        if PlanningLimits.from_settings(settings).model_dump() != plan["planning"]["budget"]:
            raise ValueError("当前规划预算与冻结计划不一致")
        result = execute_sql("SELECT 1")
        if not result.ok:
            raise ValueError(f"业务库只读探测失败（{result.error_code}）")
        samples = {sample["id"]: sample for sample in read_json(DATASET)}
        args.directory.mkdir(parents=True, exist_ok=False)
        subset = args.directory / "diagnostic-samples.json"
        selected = (args.sample_id,) if args.sample_id else IDS
        selected_samples = [samples[key] for key in selected]
        if args.clear_106_merged_years:
            selected_samples = [{**selected_samples[0], "question": CLEAR_106_MERGED_YEARS_QUESTION}]
        subset.write_text(json.dumps(selected_samples, ensure_ascii=False, indent=2), encoding="utf-8")
        evaluate_file(subset, split="dev", stage="v2-planning-diagnostic", run_dir=args.directory,
                      save=True, planning=True, **RUN_OPTIONS)
        with (args.directory / "items.jsonl").open(encoding="utf-8") as handle:
            rows = [diagnostic(record) for record in map(json.loads, handle)]
        (args.directory / "diagnostic-summary.json").write_text(
            json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"定向诊断未完成：{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
