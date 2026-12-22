"""按冻结的复验口径运行 dev 140 两臂配对并判门。"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from scripts.evaluate_planning_pair import (
    ARMS, PLAN, apply_frozen_fast_model, check_database, load_arm, report, validate_meta,
    verify_frozen_inputs,
)
from scripts.evaluate_rag_pair import DATASET, RUN_OPTIONS, read_json
from sqlmate.agent.planning import PlanningLimits
from sqlmate.evaluation.artifacts import _build_meta, sha256_file
from sqlmate.evaluation.runner import evaluate_file
from sqlmate.settings import PROJECT_ROOT, SKIP_DOTENV_ENV, get_settings, load_env_files

RETEST = PROJECT_ROOT / "docs/evaluations/planning-retest-v1.json"


def merged_plan(retest: dict, reference: dict) -> dict:
    """把复验门翻译成报告口径，其余字段继承被冻结的参照计划。"""
    if sha256_file(PLAN) != retest["reference_plan_sha256"]:
        raise ValueError("参照计划与复验计划冻结的哈希不一致")
    if any(retest[key] != reference[key] for key in ("dataset", "sample_ids", "edge_ids", "planning")):
        raise ValueError("复验计划的样本、edge 分组或规划预算与参照计划不一致")
    gates = retest["gates"]
    if (
        gates["edge_execution_control_pass_to_planning_fail_max"] != 0
        or any(gates[key] is not True for key in (
            "overall_ex_non_decrease", "edge_ex_non_decrease",
            "complete_usage", "no_model_errors", "complete_pairing",
        ))
    ):
        raise ValueError("冻结复验门包含本入口未实现的判据")
    return {
        **reference,
        "gates": {
            "edge_execution": "non_decrease",
            "overall_ex": "non_decrease",
            "edge_ex": "non_decrease",
            "token_growth": gates["token_growth_max"],
            "p95_wall_growth": gates["p95_wall_growth_max"],
            "complete_usage": True,
            "no_model_errors": True,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "directory", nargs="?", type=Path, default=PROJECT_ROOT / "artifacts/runs/v2-planning-retest",
    )
    parser.add_argument("--report-only", action="store_true")
    parser.add_argument(
        "--resume", action="store_true",
        help="已完成的臂也续跑，用于重跑被剔除的故障记录",
    )
    parser.add_argument("--env-file", type=Path, action="append")
    args = parser.parse_args()
    directory = args.directory
    try:
        plan = merged_plan(read_json(RETEST), read_json(PLAN))
        pair_id = sha256_file(RETEST)
        if not args.report_only:
            load_env_files(args.env_file or [])
            os.environ[SKIP_DOTENV_ENV] = "1"
            verify_frozen_inputs(plan)
            apply_frozen_fast_model(plan)
            settings = get_settings()
            if not settings.llm_api_key.get_secret_value():
                raise ValueError("请显式注入 LLM_API_KEY")
            preview = _build_meta("preview", DATASET, 140, ARMS[0], "dev", None, settings=settings, **RUN_OPTIONS)
            validate_meta(preview, plan)
            if settings.model_for("fast") != plan["fast_model"]:
                raise ValueError("fast 模型与冻结计划不一致")
            if PlanningLimits.from_settings(settings).model_dump() != plan["planning"]["budget"]:
                raise ValueError("规划预算与冻结计划不一致")
            check_database(settings, plan)
            directory.mkdir(parents=True, exist_ok=True)
            frozen = directory / "retest-plan.json"
            if not frozen.exists():
                with frozen.open("xb") as output:
                    output.write(RETEST.read_bytes())
            if sha256_file(frozen) != pair_id:
                raise ValueError("运行目录已有其他复验计划")
            for stage in ARMS:
                check_database(settings, plan)
                arm = directory / stage
                meta_path = arm / "run.json"
                previous = read_json(meta_path) if meta_path.exists() else None
                if previous is not None:
                    validate_meta(previous, plan)
                    if previous.get("planning_pair_id") != pair_id or previous["stage"] != stage:
                        raise ValueError(f"{stage} 已有其他运行")
                if previous is None or args.resume or previous.get("history") != "completed":
                    evaluate_file(
                        DATASET, split="dev", stage=stage, save=True, run_dir=arm,
                        resume=previous is not None, planning=stage == ARMS[1],
                        planning_pair_id=pair_id, **RUN_OPTIONS,
                    )
                load_arm(arm, plan, pair_id, stage)
            check_database(settings, plan)
        if sha256_file(directory / "retest-plan.json") != pair_id:
            raise ValueError("报告目录的复验计划与冻结文件不一致")
        passed = report(directory, plan, pair_id)
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"复验配对未完成：{exc}\n")
    print(directory / "planning-pair-report.md")
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
