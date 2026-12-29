"""按冻结计划运行 Planning 双臂配对或离线复核。"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

from scripts.evaluate_planning_pair import (
    ARMS, EXTERNAL_FAILURE_POLICY, PLAN, apply_frozen_fast_model, check_database, infra_failures, load_arm,
    report, validate_arm_meta, validate_meta, verify_frozen_inputs,
)
from scripts.evaluate_rag_pair import DATASET, RUN_OPTIONS, read_json
from sqlmate.agent.planning.loop import PlanningLimits, planning_runtime_config
from sqlmate.evaluation.artifacts import build_meta, sha256_file, sha256_text
from sqlmate.evaluation.runner import evaluate_file
from sqlmate.llm import create_chat_model
from sqlmate.model_pacing import PACING_ENV
from sqlmate.observability.model_http import model_http_phase
from sqlmate.settings import PROJECT_ROOT, SKIP_DOTENV_ENV, Settings, get_settings, load_env_files

RETEST = PROJECT_ROOT / "docs/evaluations/planning-retest-v1.json"
RETEST_V2 = PROJECT_ROOT / "docs/evaluations/planning-retest-v2.json"
SMOKE_V3 = PROJECT_ROOT / "docs/evaluations/planning-smoke-v3.json"
RETEST_V4 = PROJECT_ROOT / "docs/evaluations/planning-retest-v4.json"
RETEST_V5 = PROJECT_ROOT / "docs/evaluations/planning-retest-v5.json"
RETEST_V6 = PROJECT_ROOT / "docs/evaluations/planning-retest-v6.json"
PROBE_ROUTES_SOURCE = PROJECT_ROOT / "sqlmate/agent/planning_routes.py"
RUNS = PROJECT_ROOT / "artifacts/runs"
RUN_PLAN_FILENAME = "retest-plan.json"
PROBE_ATTEMPTS = 3
PROBE_MAX_LATENCY_S = 20.0


def arm_items(arm: Path) -> dict[str, dict[str, Any]]:
    """读取某臂已落盘的逐题记录；容忍进程中断留下的残缺行。"""
    path = arm / "items.jsonl"
    if not path.exists():
        return {}
    items: dict[str, dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        key = (item.get("sample") or {}).get("id")
        if key:
            items[key] = item
    return items


def needs_rerun(
    previous: dict[str, Any] | None, recorded: int, expected: int, resume: bool,
) -> bool:
    """未完成、记录不全或刚剔除过故障记录的臂都要（补）跑。"""
    return (
        previous is None or resume
        or previous.get("history") != "completed"
        or recorded < expected
    )


def archive_contaminated(
    directory: Path, stage: str, arm: Path, bad: dict[str, list[str]],
    *, reason: str = "超时或网关故障污染，本轮判为无效并隔离故障记录",
) -> None:
    """把故障记录移出 items.jsonl 并留档，使 --resume 只补跑这些题。"""
    kept: list[str] = []
    moved: list[str] = []
    for line in (arm / "items.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            key = (json.loads(line).get("sample") or {}).get("id")
        except ValueError:
            key = None
        (moved if key in bad or key is None else kept).append(line)
    with (directory / "contaminated-items.jsonl").open("a", encoding="utf-8") as handle:
        handle.writelines(f"{line}\n" for line in moved)
    (arm / "items.jsonl").write_text("".join(f"{line}\n" for line in kept), encoding="utf-8")
    (directory / "invalid-run.json").write_text(json.dumps({
        "stage": stage,
        "reason": reason,
        "sample_count": len(bad),
        "sample_ids": sorted(bad),
        "causes": {key: bad[key] for key in sorted(bad)},
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@model_http_phase("probe")
def probe_model(settings: Settings, attempts: int = PROBE_ATTEMPTS) -> dict[str, Any]:
    """跑前探针：慢窗口直接拒绝开跑，避免把网关抖动烧成一个结论。"""
    from langchain_core.messages import HumanMessage

    model = create_chat_model(
        streaming=False, enable_thinking=False,
        settings=settings.model_copy(
            update={"llm_timeout": PROBE_MAX_LATENCY_S, "llm_max_retries": 0}
        ),
    )
    latencies: list[float] = []
    try:
        for _ in range(attempts):
            started = time.monotonic()
            model.invoke([HumanMessage(content="回复 ok")])
            latencies.append(time.monotonic() - started)
    except Exception as exc:
        raise ValueError(f"模型连通性探针失败（{type(exc).__name__}），当前窗口不适合跑配对") from exc
    worst = max(latencies)
    if worst > PROBE_MAX_LATENCY_S:
        raise ValueError(
            f"模型连通性探针 {worst:.1f}s 超过 {PROBE_MAX_LATENCY_S:.0f}s 上限，"
            "当前窗口不适合跑配对"
        )
    return {
        "attempts": attempts,
        "latencies_s": [round(value, 3) for value in latencies],
        "p50_s": round(sorted(latencies)[attempts // 2], 3),
        "max_s": round(worst, 3),
    }



def merged_plan(
    retest: dict[str, Any], reference: dict[str, Any], *, reference_path: Path | None = None,
) -> dict[str, Any]:
    """把复验门翻译成报告口径，其余字段继承被冻结的参照计划。"""
    if sha256_file(reference_path or PLAN) != retest["reference_plan_sha256"]:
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


def plan_id(plan: dict[str, Any]) -> str:
    return sha256_text(json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def effective_plan() -> dict[str, Any]:
    override = read_json(RETEST_V2)
    if (
        override["version"] != 2 or override["failure_policy"] != EXTERNAL_FAILURE_POLICY
        or override["base_retest_sha256"] != sha256_file(RETEST)
    ):
        raise ValueError("v2 复验口径或继承的 v1 冻结计划不一致")
    retest = read_json(RETEST)
    plan = merged_plan(retest, read_json(PLAN))
    return {
        **plan,
        "retest_version": 2,
        "base_retest_sha256": override["base_retest_sha256"],
        "reference_plan_sha256": retest["reference_plan_sha256"],
        "failure_policy": override["failure_policy"],
        "planning": {**plan["planning"], "runtime": override["planning_runtime"]},
    }


def effective_smoke_plan(base: dict[str, Any] | None = None) -> dict[str, Any]:
    smoke = read_json(SMOKE_V3)
    if (
        smoke["version"] != 3 or smoke["base_retest_v2_sha256"] != sha256_file(RETEST_V2)
        or smoke["probe"] != {"attempts": PROBE_ATTEMPTS, "max_latency_s": PROBE_MAX_LATENCY_S}
    ):
        raise ValueError("smoke 冻结版本、父计划或探针配置不一致")
    if base is None:
        base = effective_plan()
    verify_frozen_inputs(base)
    ids = smoke["sample_ids"]
    selected = set(ids)
    edge_ids = [key for key in base["edge_ids"] if key in selected]
    if not 10 <= len(ids) <= 15 or ids != [key for key in base["sample_ids"] if key in selected] or not edge_ids:
        raise ValueError("smoke 必须按冻结 dev 顺序选取 10–15 道不重复样本并包含 edge")
    runtime = smoke["planning_runtime"]
    return {
        **base,
        "retest_version": 3,
        "scope": "dev_smoke",
        "base_retest_v2_sha256": smoke["base_retest_v2_sha256"],
        "source_sample_count": base["dataset"]["sample_count"],
        "reference_gold_sha256": smoke["reference_gold_sha256"],
        "dataset": {**base["dataset"], "sample_count": len(ids)},
        "sample_ids": ids,
        "edge_ids": edge_ids,
        "probe": smoke["probe"],
        "gates": {**base["gates"], "edge_execution": "no_regressions"},
        "planning": {**base["planning"], "runtime": runtime},
        "repair_rule": "Planning no-candidate fallback shares the remaining M3 revision budget",
    }


def effective_full_plan() -> dict[str, Any]:
    full = read_json(RETEST_V4)
    base = effective_plan()
    smoke = effective_smoke_plan(base)
    if full["version"] != 4 or full["base_smoke_pair_id"] != plan_id(smoke):
        raise ValueError("全量复验与已验证的 smoke 配置不一致")
    if (
        full["sample_count"] != len(base["sample_ids"])
        or full["edge_count"] != len(base["edge_ids"])
        or full["reference_gold_sha256"] != base["reference_gold_sha256"]
        or full["arm_order"] != list(ARMS)
        or full["gates"] != {**smoke["gates"], "complete_pairing": True}
    ):
        raise ValueError("全量复验分组、gold、两臂顺序或验收门与冻结口径不一致")
    return {
        **smoke,
        **{key: base[key] for key in ("dataset", "sample_ids", "edge_ids", "reference_gold_sha256")},
        "retest_version": 4,
        "scope": "dev_full",
        "base_smoke_pair_id": full["base_smoke_pair_id"],
        "arm_order": full["arm_order"],
        "gates": full["gates"],
    }


def effective_probe_route_full_plan() -> dict[str, Any]:
    frozen = read_json(RETEST_V5)
    base = effective_full_plan()
    if (
        frozen["version"] != 5 or frozen["base_full_pair_id"] != plan_id(base)
        or frozen["gates"] != {**base["gates"], "overall_execution": "non_decrease"}
        or frozen["model_http_pacing_rpm"] != 20
    ):
        raise ValueError("必做探查全量复验与冻结的样本、验收门或限速设置不一致")
    if frozen["probe_routes_sha256"] != sha256_file(PROBE_ROUTES_SOURCE):
        raise ValueError("必做探查路由代码与冻结计划不一致")
    return {
        **base,
        "retest_version": 5,
        "base_full_pair_id": frozen["base_full_pair_id"],
        "qualifying_smoke": frozen["qualifying_smoke"],
        "probe_routes_sha256": frozen["probe_routes_sha256"],
        "model_http_pacing_rpm": frozen["model_http_pacing_rpm"],
        "gates": frozen["gates"],
        "planning": {**base["planning"], "runtime": frozen["planning_runtime"]},
    }


def effective_probe_constraint_full_plan() -> dict[str, Any]:
    frozen = read_json(RETEST_V6)
    base = effective_full_plan()
    if (
        frozen["version"] != 6 or frozen["base_full_pair_id"] != plan_id(base)
        or frozen["gates"] != {**base["gates"], "overall_execution": "non_decrease"}
        or frozen["model_http_pacing_rpm"] != 20
    ):
        raise ValueError("约束校验全量复验与冻结的样本、验收门或限速设置不一致")
    if frozen["probe_routes_sha256"] != sha256_file(PROBE_ROUTES_SOURCE):
        raise ValueError("必做探查路由代码与冻结计划不一致")
    return {
        **base,
        "retest_version": 6,
        "base_full_pair_id": frozen["base_full_pair_id"],
        "qualifying_smoke": frozen["qualifying_smoke"],
        "probe_routes_sha256": frozen["probe_routes_sha256"],
        "model_http_pacing_rpm": frozen["model_http_pacing_rpm"],
        "gates": frozen["gates"],
        "planning": {**base["planning"], "runtime": frozen["planning_runtime"]},
    }


def report_plan(directory: Path) -> tuple[dict[str, Any], str]:
    snapshot = directory / RUN_PLAN_FILENAME
    plan = read_json(snapshot)
    if (
        plan.get("retest_version") == 2
        or (plan.get("retest_version") == 3 and plan.get("scope") == "dev_smoke")
        or (plan.get("retest_version") in (4, 5, 6) and plan.get("scope") == "dev_full")
    ) and plan["failure_policy"] == EXTERNAL_FAILURE_POLICY:
        # 完整快照的 ID 由 report/load_arm 与两臂 run.json 校验。
        return plan, plan_id(plan)
    if plan.get("version") == 1 and "retest_version" not in plan:
        # 首轮复验的参照配对保存在相邻产物目录，使用的是旧 dev 哈希。
        for reference in (PLAN, directory.parent / "v2-planning-pair" / "pair-plan.json"):
            if reference.exists() and sha256_file(reference) == plan["reference_plan_sha256"]:
                return merged_plan(plan, read_json(reference), reference_path=reference), sha256_file(snapshot)
        raise ValueError("旧复验快照缺少与其哈希匹配的参照计划")
    raise ValueError("报告目录缺少受支持的冻结复验计划")


def validate_run_directory(
    directory: Path, plan: dict[str, Any], pair_id: str,
) -> dict[str, dict[str, Any]]:
    snapshot = directory / RUN_PLAN_FILENAME
    if snapshot.exists():
        if plan_id(read_json(snapshot)) != pair_id:
            raise ValueError("运行目录已有其他复验计划，请使用新目录")
    elif any((directory / stage).exists() for stage in ARMS):
        raise ValueError("运行目录缺少冻结复验计划，请使用新目录")

    previous = {}
    for stage in ARMS:
        meta_path = directory / stage / "run.json"
        if not meta_path.exists():
            if meta_path.with_name("items.jsonl").exists():
                raise ValueError(f"{stage} 有逐题记录但缺少 run.json，无法续跑")
            continue
        meta = read_json(meta_path)
        validate_arm_meta(meta, plan, pair_id, stage)
        previous[stage] = meta
    return previous


def validate_active_config(settings: Settings, plan: dict[str, Any]) -> None:
    pacing_rpm = plan.get("model_http_pacing_rpm")
    if pacing_rpm is not None and (os.environ.get(PACING_ENV) != "1" or settings.llm_http_rpm != pacing_rpm):
        raise ValueError(f"本次复验要求两臂共用滚动限速 {pacing_rpm} RPM，请设置 {PACING_ENV}=1 和 LLM_HTTP_RPM={pacing_rpm}")
    if planning_runtime_config(settings) != plan["planning"]["runtime"]:
        raise ValueError("Planning 提示词或运行配置与冻结计划不一致，请重新冻结后使用新目录")
    preview = build_meta(
        "preview", DATASET, len(plan["sample_ids"]), ARMS[0], "dev", None, settings=settings, **RUN_OPTIONS,
    )
    validate_meta(preview, plan)
    if settings.model_for("fast") != plan["fast_model"]:
        raise ValueError("fast 模型与冻结计划不一致")
    if PlanningLimits.from_settings(settings).model_dump() != plan["planning"]["budget"]:
        raise ValueError("规划预算与冻结计划不一致")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", type=Path)
    dataset_mode = parser.add_mutually_exclusive_group()
    dataset_mode.add_argument("--smoke", action="store_true", help="按 v3 冻结题单运行 dev smoke")
    dataset_mode.add_argument("--full", action="store_true", help="按 v4 冻结计划运行 dev 140 全量配对")
    dataset_mode.add_argument("--probe-route-full", action="store_true", help="按 v5 冻结计划运行必做探查版 dev 140 配对")
    dataset_mode.add_argument("--probe-constraint-full", action="store_true", help="按 v6 冻结计划运行约束校验版 dev 140 配对")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--report-only", action="store_true")
    mode.add_argument("--preflight-only", action="store_true", help="离线校验计划、配置及续跑目录，不调用模型或数据库")
    parser.add_argument(
        "--resume", action="store_true",
        help="已完成的臂也强制续跑；默认只在未完成或记录不全时补跑",
    )
    parser.add_argument("--env-file", type=Path, action="append")
    args = parser.parse_args()
    use_sample_ids = args.smoke or args.full or args.probe_route_full or args.probe_constraint_full
    if args.probe_constraint_full:
        load_plan, default_dir = effective_probe_constraint_full_plan, "v2-planning-retest-v6"
    elif args.probe_route_full:
        load_plan, default_dir = effective_probe_route_full_plan, "v2-planning-retest-v5"
    elif args.full:
        load_plan, default_dir = effective_full_plan, "v2-planning-retest-v4"
    elif args.smoke:
        load_plan, default_dir = effective_smoke_plan, "v2-planning-smoke-v3"
    else:
        load_plan, default_dir = effective_plan, "v2-planning-retest-v2"
    directory = args.directory or RUNS / default_dir
    try:
        if args.report_only:
            plan, pair_id = report_plan(directory)
        else:
            plan = load_plan()
            pair_id = plan_id(plan)
            previous_arms = validate_run_directory(directory, plan, pair_id)
            load_env_files(args.env_file or [])
            os.environ[SKIP_DOTENV_ENV] = "1"
            if not use_sample_ids:
                verify_frozen_inputs(plan)
            apply_frozen_fast_model(plan)
            settings = get_settings()
            validate_active_config(settings, plan)
            if args.preflight_only:
                print(f"离线校验通过：每臂 {len(plan['sample_ids'])} 题，配对 ID {pair_id}。")
                return 0
            if not settings.llm_api_key.get_secret_value():
                raise ValueError("请显式注入 LLM_API_KEY")
            if use_sample_ids and "sqlmate_dsn" not in settings.model_fields_set:
                raise ValueError("请显式注入 SQLMATE_DSN")
            check_database(settings, plan)
            directory.mkdir(parents=True, exist_ok=True)
            probe = probe_model(settings)
            (directory / "model-probe.json").write_text(
                json.dumps(probe, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
            )
            print(f"模型连通性探针 P50 {probe['p50_s']}s / max {probe['max_s']}s。")
            frozen = directory / RUN_PLAN_FILENAME
            if not frozen.exists():
                with frozen.open("x", encoding="utf-8") as output:
                    json.dump(plan, output, ensure_ascii=False, indent=2)
                    output.write("\n")
            if plan_id(read_json(frozen)) != pair_id:
                raise ValueError("运行目录已有其他复验计划")
            for stage in ARMS:
                check_database(settings, plan)
                arm = directory / stage
                previous = previous_arms.get(stage)
                if needs_rerun(
                    previous, len(arm_items(arm)), len(plan["sample_ids"]), args.resume,
                ):
                    evaluate_file(
                        DATASET, split="dev", stage=stage, save=True, run_dir=arm,
                        resume=previous is not None, planning=stage == ARMS[1],
                        expected_planning_runtime=plan["planning"]["runtime"] if stage == ARMS[1] else None,
                        planning_pair_id=pair_id, **RUN_OPTIONS,
                        **({"sample_ids": plan["sample_ids"]} if use_sample_ids else {}),
                    )
                bad = infra_failures(arm_items(arm), plan["failure_policy"])
                if bad:
                    archive_contaminated(
                        directory, stage, arm, bad, reason="外部调用故障污染，本轮判为无效并隔离故障记录",
                    )
                    raise ValueError(
                        f"{stage} 出现 {len(bad)} 条外部调用故障，已归档到 contaminated-items.jsonl "
                        "并从 items.jsonl 剔除；请在同一目录用 --resume 补跑"
                    )
                load_arm(arm, plan, pair_id, stage)
            check_database(settings, plan)
            plan, pair_id = report_plan(directory)
        passed = report(directory, plan, pair_id)
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"复验配对未完成：{exc}\n")
    print(directory / "planning-pair-report.md")
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
