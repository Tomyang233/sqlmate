"""运行和离线审阅 v2.2.4 冻结的 dev 140 配对。"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import math
import os
import statistics
from pathlib import Path
from typing import Any

from scripts.compare_runs import paired_counts
from scripts.evaluate_rag_pair import (
    DATASET, REFERENCE, RUN_OPTIONS, V1_DEV_SHA256, llm_error_items, percentile95, read_json, token_cost, total,
)
from sqlmate.agent.planning.loop import PlanningLimits, planning_runtime_config
from sqlmate.agent.planning.fallback import FALLBACK_TIMEOUT
from sqlmate.agent.planning.tools import TOOL_CONTRACT_VERSION
from sqlmate.agent.planning.trace import TRACE_VERSION
from sqlmate.evaluation.artifacts import build_meta, sha256_file, sha256_text
from sqlmate.evaluation.dataset.dataset import load_samples
from sqlmate.evaluation.dataset.dataset import content_sha256
from sqlmate.evaluation.planning_replay import replay_item
from sqlmate.evaluation.runner import evaluate_file
from sqlmate.execution.sandbox import execute_sql
from sqlmate.settings import PROJECT_ROOT, SKIP_DOTENV_ENV, Settings, get_settings, load_env_files

PLAN = PROJECT_ROOT / "docs/evaluations/planning-pair.json"
ARMS = ("m2m3", "v2-planning")
STABLE_CODE = ("schema_hash", "system_prompt_hash", "business_semantics_hash")
FULL_COUNTS = {
    "customers": 99441, "orders": 99441, "order_items": 112650,
    "order_payments": 103886, "order_reviews": 99224, "products": 32951,
    "sellers": 3095, "geolocation": 1000163, "product_category_translation": 71,
}


def gold_digest(items: dict[str, Any]) -> str:
    return sha256_text(json.dumps({key: row["gold"] for key, row in items.items()}, sort_keys=True))


# 历史冻结计划保留当时的污染判定。
INFRA_TERMINALS = frozenset({"time_budget", "tool_timeout", "model_error"})
INFRA_ERROR_CODES = frozenset({
    "planning_time_budget", "planning_tool_timeout", "planning_model_error",
})
LEGACY_FAILURE_POLICY = "legacy"
EXTERNAL_FAILURE_POLICY = "external-only-v2"
EXTERNAL_TERMINALS = frozenset({"model_error", "tool_connection_error"})
EXTERNAL_ERROR_CODES = frozenset({"planning_model_error", "planning_tool_connection_error", "connection_error"})
LOCAL_LIMITS = frozenset({
    "time_budget", "step_budget", "token_budget", "tool_budget", "revision_budget", "tool_timeout", "timeout",
    FALLBACK_TIMEOUT.removeprefix("planning_"),
})


def _item_reasons(item: dict[str, Any]) -> list[str]:
    reasons = []
    for attempt in item.get("attempts") or []:
        reasons.append(attempt.get("error_code"))
        planning = attempt.get("planning") or {}
        terminal = planning.get("terminal") or {}
        reasons.append(terminal.get("reason"))
        fallback = planning.get("fallback") or {}
        reasons.extend(call.get("error_code") for call in fallback.get("attempts", ()))
        if fallback.get("stop_reason") == "time_budget":
            reasons.append(FALLBACK_TIMEOUT)
    reasons.append((item.get("final") or {}).get("error_code"))
    return list(dict.fromkeys(reason for reason in reasons if reason))


def item_infra_reasons(item: dict[str, Any], policy: str = LEGACY_FAILURE_POLICY) -> list[str]:
    """按运行冻结的口径读取基础设施故障证据。"""
    if policy == EXTERNAL_FAILURE_POLICY:
        allowed = EXTERNAL_TERMINALS | EXTERNAL_ERROR_CODES
        reasons = _item_reasons(item)
        return [reason for reason in reasons if reason in allowed or reason.startswith("llm_error")]
    elif policy == LEGACY_FAILURE_POLICY:
        allowed = INFRA_TERMINALS | INFRA_ERROR_CODES
    else:
        raise ValueError(f"未知的故障判定口径：{policy}")
    return [reason for reason in _item_reasons(item) if reason in allowed]


def infra_failures(
    items: dict[str, dict[str, Any]], policy: str = LEGACY_FAILURE_POLICY,
) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {key: ["llm_error"] for key in llm_error_items(items)}
    for key, item in items.items():
        extra = [reason for reason in item_infra_reasons(item, policy) if reason not in found.get(key, ())]
        if extra:
            found.setdefault(key, []).extend(extra)
    return found



def freeze() -> dict[str, Any]:
    reference = read_json(REFERENCE)
    samples = load_samples(DATASET)
    ids = [sample.id for sample in samples]
    edge = [sample.id for sample in samples if sample.category == "edge"]
    if (
        len(ids) != 140 or len(set(ids)) != 140 or len(edge) != 22
        or any(sample.split != "dev" for sample in samples)
        or sha256_file(DATASET) != V1_DEV_SHA256
    ):
        raise ValueError("冻结源必须与 v1 最终版 dev 140 一致")
    with REFERENCE.with_name("items.jsonl").open(encoding="utf-8") as source:
        gold_rows = {item["sample"]["id"]: item for item in map(json.loads, source)}
    if set(gold_rows) != set(ids) or any(not row["gold"]["result_hash"] for row in gold_rows.values()):
        raise ValueError("v1 参考运行缺少完整的 dev gold 结果")
    return {
        "version": 1,
        "reference_run_id": reference["run_id"],
        "dataset": {
            **reference["dataset"], "path": "data/eval/dev.json", "sha256": V1_DEV_SHA256,
            "content_sha256": content_sha256(DATASET),
        },
        "sample_ids": ids,
        "edge_ids": edge,
        "edge_rule": "sample.category == edge",
        "model": reference["model"],
        "fast_model": reference["model"]["name"],
        "database": {
            key: reference["database"][key]
            for key in ("name", "statement_timeout_ms", "max_rows", "manifest_sha256")
        },
        "table_counts": FULL_COUNTS,
        "reference_gold_sha256": gold_digest(gold_rows),
        "code": {key: reference["code"][key] for key in STABLE_CODE},
        "clarify": reference["clarify"],
        "repair": reference["repair"],
        "rag": False,
        "planning": {
            "enabled": True, "tool_contract_version": TOOL_CONTRACT_VERSION,
            "trace_version": TRACE_VERSION, "budget": PlanningLimits().model_dump(),
        },
        "gates": {"edge_execution": "strict_increase", "overall_ex": "non_decrease",
                  "token_growth": 0.20, "p95_wall_growth": 0.25},
        "execution_rule": "selected attempt has nonempty SQL and execution_ok is true",
        "wall_rule": "evaluate_file per-item wall including gold, M2, planning and repairs; nearest-rank P95",
        "token_rule": "sum all attempt and M2 detection model tokens; missing usage invalidates the token gate",
        "repair_rule": "shared M3 configuration; Planning revisions use its cap in place of a second repair loop",
    }



def verify_frozen_inputs(plan: dict[str, Any]) -> None:
    if (
        plan["version"] != 1 or plan["dataset"]["sha256"] != V1_DEV_SHA256
        or sha256_file(DATASET) != plan["dataset"]["sha256"]
        or content_sha256(DATASET) != plan["dataset"]["content_sha256"]
    ):
        raise ValueError("当前数据文件与冻结 dev 快照不一致")
    samples = load_samples(DATASET)
    if (
        len(samples) != 140 or any(sample.split != "dev" for sample in samples)
        or [sample.id for sample in samples] != plan["sample_ids"]
        or [sample.id for sample in samples if sample.category == "edge"] != plan["edge_ids"]
    ):
        raise ValueError("当前样本或 edge 分组与冻结计划不一致")
    if (
        plan["planning"]["tool_contract_version"] != TOOL_CONTRACT_VERSION
        or plan["planning"]["trace_version"] != TRACE_VERSION
    ):
        raise ValueError("工具契约或轨迹版本与冻结计划不一致")

def validate_meta(meta: dict[str, Any], plan: dict[str, Any]) -> None:
    if any(meta[key] != plan[key] for key in ("dataset", "model", "clarify", "repair")):
        raise ValueError("数据、模型、澄清或修复配置与冻结计划不一致")
    for section in ("database", "code"):
        if any(meta[section][key] != value for key, value in plan[section].items()):
            raise ValueError(f"{section} 与冻结计划不一致")


def check_database(settings: Settings, plan: dict[str, Any]) -> None:
    # 一次只读语句获得同一个数据库快照下的整库计数。
    sql = ", ".join(f'(SELECT COUNT(*) FROM public."{table}") AS "{table}"' for table in plan["table_counts"])
    result = execute_sql("SELECT " + sql, dsn=settings.sqlmate_dsn, max_rows=1)
    if not result.ok:
        raise ValueError(f"全量库探查失败（{result.error_code}）")
    counts = dict(zip(result.columns, result.rows[0], strict=True))
    if counts != plan["table_counts"]:
        raise ValueError("目标库表行数与冻结全量库不一致")


def validate_arm_meta(meta: dict[str, Any], plan: dict[str, Any], pair_id: str, stage: str) -> None:
    validate_meta(meta, plan)
    if (
        meta.get("stage") != stage
        or meta.get("planning_pair_id") != pair_id or meta.get("knowledge") is not None
        or meta.get("planning_pair_fast_model") != plan["fast_model"]
        or meta.get("planning") != (plan["planning"] if stage == ARMS[1] else {"enabled": False})
    ):
        raise ValueError(f"{stage} 已有其他运行或与冻结的 Planning 配置不一致")


def load_arm(
    path: Path, plan: dict[str, Any], pair_id: str, stage: str,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    meta = read_json(path / "run.json")
    validate_arm_meta(meta, plan, pair_id, stage)
    if meta.get("history") != "completed":
        raise ValueError(f"{stage} 未完成")
    items = {}
    for line in (path / "items.jsonl").read_text(encoding="utf-8").splitlines():
        item = json.loads(line)
        sample = item["sample"]
        key = sample["id"]
        wall = item["pair_wall_s"]
        final = item["final"]
        attempts = item["attempts"]
        turn = item["clarify"]["final_turn"]
        if (
            key in items or sample["split"] != "dev"
            or (sample["category"] == "edge") != (key in plan["edge_ids"])
            or type(final["ex"]) is not bool or type(wall) not in (int, float)
            or not math.isfinite(wall) or wall <= 0
            or type(turn) is not int or not 1 <= turn <= len(attempts)
            or final["attempt_count"] != len(attempts)
            or any(attempt.get("attempt") != i for i, attempt in enumerate(attempts, 1))
            or any(attempts[turn - 1].get(field) != final[field] for field in ("sql", "ex"))
        ):
            raise ValueError(f"{stage}/{key} 的样本、耗时或终态不合法")
        items[key] = item
    if set(items) != set(plan["sample_ids"]):
        raise ValueError(f"{stage} 样本无法完整配对")
    if gold_digest(items) != plan["reference_gold_sha256"]:
        raise ValueError(f"{stage} 的 gold 结果与冻结快照不一致")
    return meta, items


def trace_cost(item: dict[str, Any]) -> dict[str, Any]:
    replay = replay_item(item)
    traces = [turn["planning"] for turn in replay["turns"]]
    if any(not trace or trace["version"] != TRACE_VERSION for trace in traces):
        raise ValueError(f"{replay['sample_id']} 缺少规划轨迹")
    terms = [trace["terminal"] for trace in traces]
    budget = terms[-1]["budget"]
    steps = [step for trace in traces for step in trace["steps"]]
    if [step["step"] for step in steps] != list(range(1, len(steps) + 1)):
        raise ValueError(f"{replay['sample_id']} 的规划步骤不连续")
    if sum(step.get("source") != "required_probe" for step in steps) != budget["steps"]:
        raise ValueError(f"{replay['sample_id']} 的模型决策轨迹与累计预算不一致")
    if sum(bool(step.get("tool", {}).get("dispatched")) for step in steps) != budget["tool_calls"]:
        raise ValueError(f"{replay['sample_id']} 的工具轨迹与累计预算不一致")
    for turn, trace in zip(replay["turns"], traces, strict=True):
        terminal = trace["terminal"]
        selected = terminal["selected_step"]
        candidates = {step["step"]: step["candidate_sql"] for step in trace["steps"] if "candidate_sql" in step}
        if terminal["selection"] == "baseline_fallback":
            fallback = trace.get("fallback") or {}
            attempts = fallback.get("attempts") or []
            index = fallback.get("selected_attempt")
            reproduced_sql = "" if index is None else (
                attempts[index - 1]["sql"] if type(index) is int and 1 <= index <= len(attempts) else None
            )
            if selected is not None or not attempts or reproduced_sql != turn["sql"]:
                raise ValueError(f"{replay['sample_id']} 的回退终态 SQL 无法追溯")
        elif (selected is None and turn["sql"]) or (selected is not None and candidates.get(selected) != turn["sql"]):
            raise ValueError(f"{replay['sample_id']} 的终态 SQL 无法追溯")
    fallbacks = [trace["fallback"] for trace in traces if "fallback" in trace]
    return {
        "steps": budget["steps"], "tool_calls": budget["tool_calls"],
        "reasons": [term["reason"] for term in terms],
        "fallback": any(term["selection"] in {"fallback", "baseline_fallback"} for term in terms)
        or item["clarify"]["terminated_reason"] == "degraded",
        "missing_tokens": budget["token_usage_missing"] or any(fallback["token_usage_missing"] for fallback in fallbacks),
        "model_tokens": budget["total_tokens"] + sum((fallback["tokens"] or {}).get("total_tokens", 0)
                                                     for fallback in fallbacks),
        "model_error": any(term["reason"] == "model_error" for term in terms),
        "model_error_categories": [
            step.get("model_error_category", "unknown")
            for trace in traces if trace["terminal"]["reason"] == "model_error"
            for step in trace["steps"][-1:]
        ],
    }


def report(directory: Path, plan: dict[str, Any], pair_id: str) -> bool:
    base_meta, base = load_arm(directory / ARMS[0], plan, pair_id, ARMS[0])
    exp_meta, exp = load_arm(directory / ARMS[1], plan, pair_id, ARMS[1])
    if any(base_meta[key] != exp_meta[key] for key in ("model", "database", "code")):
        raise ValueError("两臂数据库端点、代码或模型配置不一致")
    if any(base[key]["gold"] != exp[key]["gold"] or not base[key]["gold"]["result_hash"] for key in base):
        raise ValueError("两臂 gold 结果不一致或含执行失败")
    rows: list[dict[str, Any]] = []
    for key in plan["sample_ids"]:
        row: dict[str, Any] = {"id": key, "edge": key in plan["edge_ids"], "trace": trace_cost(exp[key])}
        for arm, item in (("control", base[key]), ("planning", exp[key])):
            replay = replay_item(item)
            row[arm] = {
                "ex": replay["final_ex"], "execution_ok": bool(replay["final_sql"]) and replay["final_execution_ok"],
                "final_turn": replay["final_turn"], "sql": replay["final_sql"],
                "tokens": token_cost(item), "wall_s": item["pair_wall_s"],
                "error_code": item["final"]["error_code"],
            }
        detection_cost = token_cost({**exp[key], "attempts": []})
        row["planning"]["tokens"] = (
            None if row["trace"]["missing_tokens"] or detection_cost is None
            else row["trace"]["model_tokens"] + detection_cost
        )
        rows.append(row)

    def group(group_rows: list[dict[str, Any]]) -> dict[str, Any]:
        ids = [row["id"] for row in group_rows]
        scores = [{row["id"]: row[arm]["ex"] for row in group_rows} for arm in ("control", "planning")]
        return {
            **paired_counts(ids, *scores),
            **{arm: {"ex": sum(row[arm]["ex"] for row in group_rows),
                     "ex_rate": sum(row[arm]["ex"] for row in group_rows) / len(group_rows),
                     "execution_ok": sum(row[arm]["execution_ok"] for row in group_rows),
                     "execution_rate": sum(row[arm]["execution_ok"] for row in group_rows) / len(group_rows)}
               for arm in ("control", "planning")},
        }

    overall, edge = group(rows), group([row for row in rows if row["edge"]])
    base_tokens, exp_tokens = [total([row[arm]["tokens"] for row in rows]) for arm in ("control", "planning")]
    base_wall, exp_wall = [percentile95([row[arm]["wall_s"] for row in rows]) for arm in ("control", "planning")]
    token_growth = exp_tokens / base_tokens - 1 if base_tokens and exp_tokens is not None else None
    wall_growth = exp_wall / base_wall - 1
    policy = plan.get("failure_policy", LEGACY_FAILURE_POLICY)
    external_only = policy == EXTERNAL_FAILURE_POLICY
    reasons_by_id: dict[str, list[str]] = {}
    for source in (infra_failures(base, policy), infra_failures(exp, policy)):
        for key, reasons in source.items():
            reasons_by_id.setdefault(key, []).extend(reasons)
    bad = sorted(reasons_by_id)
    valid = not bad
    infra_reason_counts = Counter(reason for reasons in reasons_by_id.values() for reason in reasons)
    config = plan["gates"]
    edge_rule = config.get("edge_execution", "strict_increase")
    if edge_rule == "no_regressions":
        edge_gate = not any(
            row["edge"] and row["control"]["execution_ok"] and not row["planning"]["execution_ok"]
            for row in rows
        )
        edge_name = "无 edge 执行对转错"
    elif edge_rule == "non_decrease":
        edge_gate = edge["planning"]["execution_ok"] >= edge["control"]["execution_ok"]
        edge_name = "edge 执行成功率不退"
    elif edge_rule == "strict_increase":
        edge_gate = edge["planning"]["execution_ok"] > edge["control"]["execution_ok"]
        edge_name = "edge 执行成功率严格上升"
    else:
        raise ValueError(f"未知的 edge 执行门：{edge_rule}")
    gates = {
        edge_name: edge_gate,
        "总体 EX 不退": overall["net"] >= 0,
        "总 token 增量达标": token_growth is not None and token_growth <= config["token_growth"],
        "墙钟 P95 增量达标": wall_growth <= config["p95_wall_growth"],
        "完整配对与可追溯终态": True,
        ("无外部调用故障污染" if external_only else "无超时或模型故障污染"): valid,
    }
    if config.get("edge_ex") == "non_decrease":
        gates["edge EX 不退"] = edge["planning"]["ex"] >= edge["control"]["ex"]
    if config.get("overall_execution") == "non_decrease":
        gates["总体执行成功率不退"] = overall["planning"]["execution_ok"] >= overall["control"]["execution_ok"]
    if config.get("complete_usage"):
        gates["模型用量完整"] = (
            exp_tokens is not None and base_tokens is not None
            and not any(row["trace"]["missing_tokens"] for row in rows)
        )
    losers = [row["id"] for row in rows if row["control"]["ex"] and not row["planning"]["ex"]]
    high_wall = sorted(rows, key=lambda row: row["planning"]["wall_s"], reverse=True)[:5]
    high_tokens = sorted(rows, key=lambda row: row["planning"]["tokens"] or 0, reverse=True)[:5]
    reason_counts = Counter(reason for row in rows for reason in row["trace"]["reasons"])
    latency_stats = {
        arm: {
            "calls": len(values), "p50": statistics.median(values),
            "p95": percentile95(values), "max": max(values),
        }
        for arm, values in (
            (arm, [float(attempt.get("latency_s") or 0) for item in arm_items.values() for attempt in item["attempts"]])
            for arm, arm_items in (("control", base), ("planning", exp))
        ) if values
    }
    metrics = {
        "pair_id": pair_id, "overall": overall, "edge": edge, "gates": gates,
        "tokens": [base_tokens, exp_tokens], "token_growth": token_growth,
        "p95_wall_s": [base_wall, exp_wall], "p95_wall_growth": wall_growth,
        "steps": sum(row["trace"]["steps"] for row in rows),
        "tool_calls": sum(row["trace"]["tool_calls"] for row in rows),
        "termination_reasons": dict(reason_counts),
        "clarification_outcomes": {
            arm: dict(Counter(item["clarify"]["terminated_reason"] for item in arm_items.values()))
            for arm, arm_items in (("control", base), ("planning", exp))
        },
        "control_repair_stops": dict(Counter(
            (item.get("repair") or {}).get("stop_reason") for item in base.values()
        )),
        "fallback_items": sum(row["trace"]["fallback"] for row in rows),
        "valid": valid, "infra_error_ids": bad,
        "infra_reason_counts": dict(infra_reason_counts),
        "model_latency_s": latency_stats,
        "regressed_ids": losers,
        "model_error_ids": sorted({row["id"] for row in rows if row["trace"]["model_error"]}),
        "model_error_categories": dict(Counter(
            category for row in rows for category in row["trace"]["model_error_categories"]
        )),
        "highest_wall": [row["id"] for row in high_wall],
        "highest_tokens": [row["id"] for row in high_tokens if row["planning"]["tokens"] is not None],
    }
    fault_label = "外部调用故障" if external_only else "超时或网关故障"
    if external_only:
        metrics["failure_policy"] = policy
        metrics["local_limit_counts"] = {
            arm: dict(Counter(
                reason for item in items.values()
                for reason in sorted({code.removeprefix("planning_") for code in _item_reasons(item)} & LOCAL_LIMITS)
            ))
            for arm, items in (("control", base), ("planning", exp))
        }
    (directory / "planning-pair-summary.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n")
    (directory / "planning-pairs.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
    if not valid:
        (directory / "invalid-run.json").write_text(json.dumps(
            {
                "reason": f"{fault_label}污染，本轮判为无效",
                "sample_count": len(bad),
                "sample_ids": bad,
                "causes": {key: reasons_by_id[key] for key in bad},
            },
            ensure_ascii=False, indent=2,
        ) + "\n", encoding="utf-8")
    validity = (
        f"有效（0 条{fault_label}）" if valid
        else f"无效，{len(bad)}/{len(rows)} 条出现{fault_label}（原因 {dict(infra_reason_counts)}）"
    )
    latency_text = "；".join(
        f"{arm} P50 {stat['p50']:.1f}s / P95 {stat['p95']:.1f}s / max {stat['max']:.1f}s"
        for arm, stat in latency_stats.items()
    ) or "无有效记录"
    scope = plan.get("scope") or ""
    smoke = scope == "dev_smoke"
    title = {
        "dev_smoke": "# Planning v3 双臂 smoke",
        "dev_full": f"# Planning v{plan.get('retest_version', 4)} dev 140 全量配对",
    }.get(scope, "# v2.2.4 配对评测")
    lines = [title, "", f"- 运行有效性：{validity}", ""]
    if smoke:
        lines += [f"每臂 {len(rows)} 道预先固定的 dev 题。验收门仅用于本次 smoke。", ""]
    lines += [
             "| 分组 | 样本量 | 执行成功 对照 → 实验 | EX 对照 → 实验 | 错转对 | 对转错 |",
             "|---|---:|---:|---:|---:|---:|"]
    for label, values in (("总体", overall), ("edge", edge)):
        left, right = values["control"], values["planning"]
        lines.append(
            f"| {label} | {values['total']} | "
            f"{left['execution_ok']} ({left['execution_rate']:.2%}) → {right['execution_ok']} ({right['execution_rate']:.2%}) | "
            f"{left['ex']} ({left['ex_rate']:.2%}) → {right['ex']} ({right['ex_rate']:.2%}) | "
            f"{values['fixed']} | {values['regressed']} |"
        )
    token_change = f"{token_growth:+.2%}" if token_growth is not None else "无法判定（缺少模型用量）"
    lines += ["", f"- 总 token {base_tokens} → {exp_tokens}，增量 {token_change}。",
              f"- 墙钟 P95 {base_wall:.3f}s → {exp_wall:.3f}s，增量 {wall_growth:+.2%}。",
              f"- 两臂单轮耗时（不同时间窗，仅作可比性参考）：{latency_text}。",
              f"- 规划 {metrics['steps']} 步，工具 {metrics['tool_calls']} 次，回退 {metrics['fallback_items']} 题。",
              f"- 终止分布 {dict(reason_counts)}。",
              f"- 澄清终态分布 {metrics['clarification_outcomes']}，对照 M3 停止分布 {metrics['control_repair_stops']}。",
              f"- 对转错 {losers or '无'}。",
              f"- 实验墙钟最高 {metrics['highest_wall']}，token 最高 {metrics['highest_tokens']}。",
              f"- {fault_label} {bad or '无'}，规划异常分类 {metrics['model_error_categories']}。"]
    if external_only:
        lines.append(f"- 自身预算和沙箱限时 {metrics['local_limit_counts']}，按原终态计入 EX、执行成功率和墙钟 P95。")
    lines += ["", "## 验收门", ""]
    if valid:
        lines += [
            *(f"- {'通过' if value else '未通过'} · {name}" for name, value in gates.items()), "",
            "逐题明细见 [planning-pairs.jsonl](planning-pairs.jsonl)。", "",
        ]
        if not all(gates.values()) and not smoke:
            lines += ["保持 Planning 默认关闭。复验使用同一冻结配置和 dev 140。预算或收益门失败须另冻方案。", ""]
    else:
        lines += [
            f"本轮因{fault_label}无效，验收门均不判定。",
            "先排除基础设施影响：运行入口会把故障题归档到 `contaminated-items.jsonl` 并从 items.jsonl 剔除，"
            "再在同一目录用 `--resume` 只补跑这些题；也可换新目录重跑。",
            "", "逐题明细见 [planning-pairs.jsonl](planning-pairs.jsonl)。", "",
        ]
    (directory / "planning-pair-report.md").write_text("\n".join(lines), encoding="utf-8")
    return valid and all(gates.values())


def apply_frozen_fast_model(plan: dict[str, Any]) -> None:
    """给两臂的进程内评测模型应用同一个冻结值。"""
    key = "LLM_FAST_MODEL"
    replaced = any(
        name.upper() == key and value and value != plan["fast_model"]
        for name, value in os.environ.items()
    )
    for name in tuple(os.environ):
        if name.upper() == key:
            os.environ[name] = plan["fast_model"]
    os.environ[key] = plan["fast_model"]
    get_settings.cache_clear()
    if replaced:
        print(f"本次配对使用冻结 fast 模型 {plan['fast_model']}（仅当前进程）。")



def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", type=Path, default=PROJECT_ROOT / "artifacts/runs/v2-planning-pair")
    parser.add_argument("--report-only", action="store_true")
    parser.add_argument("--env-file", type=Path, action="append")
    args = parser.parse_args()
    directory = args.directory
    try:
        plan = read_json(PLAN)
        pair_id = sha256_file(PLAN)
        if not args.report_only:
            load_env_files(args.env_file or [])
            os.environ[SKIP_DOTENV_ENV] = "1"
            verify_frozen_inputs(plan)
            apply_frozen_fast_model(plan)
            settings = get_settings()
            if planning_runtime_config(settings) != plan["planning"].get("runtime"):
                raise ValueError("Planning 运行配置与冻结计划不一致，请使用新冻结计划")
            preview = build_meta("preview", DATASET, 140, ARMS[0], "dev", None, settings=settings, **RUN_OPTIONS)
            if not settings.llm_api_key.get_secret_value():
                raise ValueError("请显式注入 LLM_API_KEY")
            validate_meta(preview, plan)
            if settings.model_for("fast") != plan["fast_model"]:
                raise ValueError("fast 模型与冻结计划不一致")
            if PlanningLimits.from_settings(settings).model_dump() != plan["planning"]["budget"]:
                raise ValueError("规划预算与冻结计划不一致")
            check_database(settings, plan)
            directory.mkdir(parents=True, exist_ok=True)
            frozen = directory / "pair-plan.json"
            if not frozen.exists():
                with frozen.open("xb") as output:
                    output.write(PLAN.read_bytes())
            if sha256_file(frozen) != pair_id:
                raise ValueError("运行目录已有其他配对计划")
            for stage in ARMS:
                check_database(settings, plan)
                arm = directory / stage
                meta_path = arm / "run.json"
                previous = read_json(meta_path) if meta_path.exists() else None
                if previous is not None:
                    validate_meta(previous, plan)
                    if previous.get("planning_pair_id") != pair_id or previous["stage"] != stage:
                        raise ValueError(f"{stage} 已有其他运行")
                if previous is None or previous.get("history") != "completed":
                    evaluate_file(DATASET, split="dev", stage=stage, save=True, run_dir=arm,
                                  resume=previous is not None, planning=stage == ARMS[1],
                                  expected_planning_runtime=plan["planning"]["runtime"] if stage == ARMS[1] else None,
                                  planning_pair_id=pair_id, **RUN_OPTIONS)
                load_arm(arm, plan, pair_id, stage)
            check_database(settings, plan)
        if sha256_file(directory / "pair-plan.json") != pair_id:
            raise ValueError("报告目录的配对计划与冻结文件不一致")
        passed = report(directory, plan, pair_id)
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"配对评测未完成：{exc}\n")
    print(directory / "planning-pair-report.md")
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
