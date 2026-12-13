"""纯评测汇总：首轮 / 终态 EX、归因、切片与澄清成本。"""
from __future__ import annotations

from typing import Any

from .adjudication.attribution import UNKNOWN_LABEL
from .adjudication.noise import noise_band_pp
from .results import (
    EvalItem,
    expected_error_hit,
    first_attempt_failure_type,
    first_attempt_label,
)

def _rates(results: list[EvalItem]) -> dict[str, Any]:
    total = len(results)
    exec_ok = sum(1 for r in results if r.execution_ok)
    ex = sum(1 for r in results if r.ex)
    return {
        "total": total,
        "execution_ok": exec_ok,
        "execution_rate": round(exec_ok / total, 4) if total else 0.0,
        "ex": ex,
        "ex_rate": round(ex / total, 4) if total else 0.0,
        # 配对比较时的噪声带阈值（pp）；单 run 仅作参考，信号判定需 compare_runs
        "noise_band_pp": noise_band_pp(total),
    }


def _group_by(results: list[EvalItem], field: str) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[EvalItem]] = {}
    for result in results:
        key = getattr(result, field) or "unassigned"
        groups.setdefault(key, []).append(result)
    return {key: _rates(group) for key, group in sorted(groups.items())}


def _group_by_table_count(results: list[EvalItem]) -> dict[str, dict[str, Any]]:
    groups: dict[int, list[EvalItem]] = {}
    for result in results:
        groups.setdefault(len(result.tables), []).append(result)
    return {str(key): _rates(groups[key]) for key in sorted(groups)}


def _group_by_operator(results: list[EvalItem]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[EvalItem]] = {}
    for result in results:
        for operator in result.operators or ("untagged",):
            groups.setdefault(operator, []).append(result)
    return {key: _rates(group) for key, group in sorted(groups.items())}


def _group_by_ambiguity(results: list[EvalItem]) -> dict[str, dict[str, Any]]:
    """按歧义槽位切片；非 ambiguous 样本归入 n/a（阶段 4 之后的归因入口）。"""
    groups: dict[str, list[EvalItem]] = {}
    for result in results:
        key = result.ambiguity_slot or "n/a"
        groups.setdefault(key, []).append(result)
    return {key: _rates(group) for key, group in sorted(groups.items())}


def _attribution_by_category(results: list[EvalItem]) -> dict[str, dict[str, int]]:
    groups: dict[str, dict[str, int]] = {}
    for result in results:
        label = first_attempt_label(result)
        if label is None:
            continue
        key = result.category or "unassigned"
        counts = groups.setdefault(key, {})
        counts[label] = counts.get(label, 0) + 1
    return {
        key: dict(sorted(counts.items())) for key, counts in sorted(groups.items())
    }


def _attribution_by_operator(results: list[EvalItem]) -> dict[str, dict[str, int]]:
    groups: dict[str, dict[str, int]] = {}
    for result in results:
        label = first_attempt_label(result)
        if label is None:
            continue
        for operator in result.operators or ("untagged",):
            counts = groups.setdefault(operator, {})
            counts[label] = counts.get(label, 0) + 1
    return {
        key: dict(sorted(counts.items())) for key, counts in sorted(groups.items())
    }


def _expected_error_stats(results: list[EvalItem]) -> dict[str, Any]:
    total = 0
    matched = 0
    by_code: dict[str, dict[str, int]] = {}
    for result in results:
        if not result.expected_error:
            continue
        total += 1
        bucket = by_code.setdefault(result.expected_error, {"total": 0, "matched": 0})
        bucket["total"] += 1
        if expected_error_hit(result.error_code, result.expected_error) is True:
            matched += 1
            bucket["matched"] += 1
    return {
        "total": total,
        "matched": matched,
        "missed": total - matched,
        "by_code": {code: by_code[code] for code in sorted(by_code)},
    }


def _attempt_ex(attempt: dict[str, Any]) -> bool:
    return bool(attempt.get("ex"))


def _transition_stats(results: list[EvalItem]) -> dict[str, Any]:
    """首轮 EX 与终态 EX 的双向转移（澄清增益的逐题口径）。"""
    counts = {"both_pass": 0, "fixed": 0, "regressed": 0, "both_fail": 0}
    fixed_ids: list[str] = []
    regressed_ids: list[str] = []
    for result in results:
        first = _attempt_ex(result.attempts[0]) if result.attempts else result.ex
        final = result.ex
        if first and final:
            counts["both_pass"] += 1
        elif not first and final:
            counts["fixed"] += 1
            fixed_ids.append(result.id)
        elif first and not final:
            counts["regressed"] += 1
            regressed_ids.append(result.id)
        else:
            counts["both_fail"] += 1
    return {
        **counts,
        "net": counts["fixed"] - counts["regressed"],
        "fixed_ids": fixed_ids,
        "regressed_ids": regressed_ids,
    }


def _add_token_totals(
    target: dict[str, int], tokens: dict[str, Any] | None
) -> None:
    if not tokens:
        return
    for key in target:
        target[key] += int(tokens.get(key) or 0)


def _clarify_stats(results: list[EvalItem]) -> dict[str, Any]:
    """澄清专项统计：轮数、oracle 作答、终止原因、检测与成本拆分。

    仅统计带澄清轨迹的 item（``max_turns`` 非空）。非澄清 run 返回
    ``{"enabled": False}``，与旧 summary 的读取方完全兼容。
    """
    items = [result for result in results if result.max_turns is not None]
    if not items:
        return {"enabled": False}

    outcomes: dict[str, int] = {}
    reasons: dict[str, int] = {}
    detected = 0
    divergent = 0
    tokens = {
        "detection": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        "first_turn": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        "clarify_turns": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        "total": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
    }
    latency = {"detection": 0.0, "first_turn": 0.0, "clarify_turns": 0.0}
    turns = [len(result.attempts) for result in items]

    for result in items:
        if result.clarify_detection is not None:
            detected += 1
            if result.clarify_detection.get("divergent"):
                divergent += 1
            _add_token_totals(tokens["detection"], result.clarify_detection.get("tokens"))
            latency["detection"] += float(
                result.clarify_detection.get("latency_s") or 0.0
            )
        if result.attempts:
            _add_token_totals(tokens["first_turn"], result.attempts[0].get("tokens"))
            latency["first_turn"] += float(result.attempts[0].get("latency_s") or 0.0)
        for attempt in result.attempts[1:]:
            _add_token_totals(tokens["clarify_turns"], attempt.get("tokens"))
            latency["clarify_turns"] += float(attempt.get("latency_s") or 0.0)
        if result.oracle_outcome:
            outcomes[result.oracle_outcome] = outcomes.get(result.oracle_outcome, 0) + 1
        if result.terminated_reason:
            reasons[result.terminated_reason] = reasons.get(result.terminated_reason, 0) + 1

    for key in ("detection", "first_turn", "clarify_turns"):
        for token_key, value in tokens[key].items():
            tokens["total"][token_key] += value
    total_latency = sum(latency.values())

    asked_turns = [len(result.attempts) for result in items if len(result.attempts) > 1]
    return {
        "enabled": True,
        "items": len(items),
        "detected": detected,
        "divergent": divergent,
        "asked": sum(1 for result in items if result.asked_slot is not None),
        "avg_turns_all": round(sum(turns) / len(turns), 4),
        "avg_turns_asked": (
            round(sum(asked_turns) / len(asked_turns), 4) if asked_turns else 0.0
        ),
        "oracle_outcomes": dict(sorted(outcomes.items())),
        "terminated_reasons": dict(sorted(reasons.items())),
        # 降级即回退基线；单独提一个标量，避免读方记字符串
        "degraded": reasons.get("degraded", 0),
        "tokens": tokens,
        "latency_s": {
            **{key: round(value, 3) for key, value in latency.items()},
            "total": round(total_latency, 3),
        },
    }


def _rate(numerator: int, denominator: int) -> float | None:
    """比率；分母为 0 时返回 None（JSON 序列化为 null），不臆造 0.0。"""
    return round(numerator / denominator, 4) if denominator else None


def _repair_stats(results: list[EvalItem]) -> dict[str, Any]:
    """自修复专项统计：触发 / 恢复 / EX 修复 / 退化 / 停止原因 / 错误矩阵 / 成本。

    仅统计带自修复轨迹的 item（``repair`` 非空）。非修复 run 返回
    ``{"enabled": False}``，与旧 summary 的读取方完全兼容。

    口径（见 docs/plans/stage-5-repair.md 评分表）：
    - 触发 = repair.triggered 的样本数；
    - 执行恢复 = 触发样本中终态 execution_ok=true；
    - EX 修复 = 触发样本中终态 EX=true（执行成功但 EX=false 只计恢复，不计修复）；
    - 退化 = 全量 repair-run 样本中首轮 EX=true、终态 EX=false，目标 0；
    - 错误矩阵按首轮 error_code 分行，列示触发 / 恢复 / EX 修复 / 停止原因；
    - 分母为 0 的比率输出 null；任一切片 n<10 标记 insufficient_sample。
    """
    items = [result for result in results if result.repair is not None]
    if not items:
        return {"enabled": False}

    triggered = [r for r in items if (r.repair or {}).get("triggered")]
    recovered = [r for r in triggered if (r.repair or {}).get("recovered")]
    ex_repaired = [r for r in triggered if (r.repair or {}).get("ex_repaired")]
    n_triggered = len(triggered)

    stop_reasons: dict[str, int] = {}
    by_error_rows: dict[str, dict[str, Any]] = {}
    for result in triggered:
        meta = result.repair or {}
        reason = meta.get("stop_reason") or "unknown"
        stop_reasons[reason] = stop_reasons.get(reason, 0) + 1
        code = meta.get("initial_error_code") or "unknown"
        row = by_error_rows.setdefault(
            code,
            {
                "triggered": 0,
                "recovered": 0,
                "ex_repaired": 0,
                "stop_reasons": {},
            },
        )
        row["triggered"] += 1
        if meta.get("recovered"):
            row["recovered"] += 1
        if meta.get("ex_repaired"):
            row["ex_repaired"] += 1
        row["stop_reasons"][reason] = row["stop_reasons"].get(reason, 0) + 1

    by_error: dict[str, Any] = {}
    for code in sorted(by_error_rows):
        row = by_error_rows[code]
        n = row["triggered"]
        by_error[code] = {
            "triggered": n,
            "recovered": row["recovered"],
            "ex_repaired": row["ex_repaired"],
            "execution_recovery_rate": _rate(row["recovered"], n),
            "ex_repair_rate": _rate(row["ex_repaired"], n),
            "stop_reasons": dict(sorted(row["stop_reasons"].items())),
            "insufficient_sample": n < 10,
        }

    # 退化口径：全量 repair-run 样本（不只触发集），首轮 EX=true → 终态 EX=false
    regressed = 0
    regressed_ids: list[str] = []
    for result in items:
        first = _attempt_ex(result.attempts[0]) if result.attempts else result.ex
        if first and not result.ex:
            regressed += 1
            regressed_ids.append(result.id)

    edge_items = [r for r in items if r.category == "edge"]
    edge_triggered = sum(1 for r in edge_items if (r.repair or {}).get("triggered"))

    tokens = {
        layer: {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        for layer in ("first", "repair", "total")
    }
    latency = {"first": 0.0, "repair": 0.0, "total": 0.0}
    for result in items:
        meta = result.repair or {}
        meta_tokens = meta.get("tokens") or {}
        meta_latency = meta.get("latency_s") or {}
        for layer in ("first", "repair", "total"):
            _add_token_totals(tokens[layer], meta_tokens.get(layer))
            latency[layer] += float(meta_latency.get(layer) or 0.0)

    return {
        "enabled": True,
        "items": len(items),
        "triggered": n_triggered,
        "recovered": len(recovered),
        "ex_repaired": len(ex_repaired),
        "regressed": regressed,
        "regressed_ids": regressed_ids,
        "execution_recovery_rate": _rate(len(recovered), n_triggered),
        "ex_repair_rate": _rate(len(ex_repaired), n_triggered),
        "stop_reasons": dict(sorted(stop_reasons.items())),
        "by_error": by_error,
        "insufficient_sample": n_triggered < 10,
        "edge": {
            "items": len(edge_items),
            "triggered": edge_triggered,
            "insufficient_sample": edge_triggered < 10,
        },
        "tokens": tokens,
        "latency_s": {key: round(value, 3) for key, value in latency.items()},
    }


def summarize(results: list[EvalItem]) -> dict[str, Any]:
    """汇总评测结果。

    失败分布（failure_types / attribution / semantic_*）固定取首轮 attempts[0]，
    避免自修复或后续重试成功后首轮错误从分布中消失；终态分布单独放在
    final_failure_types 中。

    同时输出 EX@first / EX@final、首轮→终态双向转移（transitions）、澄清专项
    统计（clarify）与自修复专项统计（repair：触发 / 恢复 / EX 修复 / 错误矩阵 /
    分层成本）。非澄清 run 的 clarify 与非修复 run 的 repair 均为
    ``{"enabled": False}``，旧读取方无需改动。
    """
    total = len(results)
    if total == 0:
        return {"total": 0}

    latencies = sorted(r.latency_s for r in results)
    p50_index = min(len(latencies) - 1, int(len(latencies) * 0.5))
    p95_index = min(len(latencies) - 1, int(len(latencies) * 0.95))

    attribution: dict[str, int] = {}
    failure_types: dict[str, int] = {}
    semantic_labels: dict[str, int] = {}
    final_failure_types: dict[str, int] = {}
    for result in results:
        if result.failure_type:
            final_failure_types[result.failure_type] = (
                final_failure_types.get(result.failure_type, 0) + 1
            )

        failure_type = first_attempt_failure_type(result)
        if failure_type:
            failure_types[failure_type] = failure_types.get(failure_type, 0) + 1
        label = first_attempt_label(result)
        if label:
            attribution[label] = attribution.get(label, 0) + 1
            if failure_type == "semantic":
                semantic_labels[label] = semantic_labels.get(label, 0) + 1

    semantic_failures = failure_types.get("semantic", 0)
    attributed_semantic = sum(
        count for label, count in semantic_labels.items() if label != UNKNOWN_LABEL
    )

    token_totals = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    token_items = 0
    for result in results:
        if not result.tokens:
            continue
        token_items += 1
        for key in token_totals:
            token_totals[key] += int(result.tokens.get(key) or 0)

    exec_ok = sum(1 for r in results if r.execution_ok)
    ex = sum(1 for r in results if r.ex)
    # EX@first：首轮基线（澄清 run 中即 turn 1）；单轮下与终态 EX 相同
    ex_first = sum(
        1
        for r in results
        if (_attempt_ex(r.attempts[0]) if r.attempts else r.ex)
    )
    llm_errors = sum(
        1 for r in results if r.error_code and r.error_code.startswith("llm_error")
    )
    evaluated_total = total - llm_errors

    summary: dict[str, Any] = {
        "total": total,
        "execution_ok": exec_ok,
        "execution_rate": round(exec_ok / total, 4),
        "ex": ex,
        "ex_rate": round(ex / total, 4),
        # 主指标 EX@final（澄清后）与观测指标 EX@first（首轮基线）并列
        "ex_first": ex_first,
        "ex_first_rate": round(ex_first / total, 4),
        "ex_final": ex,
        "ex_final_rate": round(ex / total, 4),
        "transitions": _transition_stats(results),
        # 澄清专项统计；非澄清 run 为 {"enabled": False}，旧读取方无感
        "clarify": _clarify_stats(results),
        # 自修复专项统计；非修复 run 为 {"enabled": False}，旧读取方无感
        "repair": _repair_stats(results),
        # 参考值：LLM 调用失败不是模型能力问题，主指标分母仍固定为 total
        "ex_rate_excluding_llm_errors": (
            round(ex / evaluated_total, 4) if evaluated_total else 0.0
        ),
        "avg_latency_s": round(sum(latencies) / total, 3),
        "p50_latency_s": round(latencies[p50_index], 3),
        "p95_latency_s": round(latencies[p95_index], 3),
        "max_latency_s": round(latencies[-1], 3),
        "errors": {
            r.error_code: sum(1 for x in results if x.error_code == r.error_code)
            for r in results
            if r.error_code
        },
        "gold_errors": sum(
            1 for r in results if r.error_code and r.error_code.startswith("gold_error")
        ),
        "llm_errors": llm_errors,
        "result_truncated": sum(1 for r in results if r.result_truncated),
        "failure_types": failure_types,
        "final_failure_types": final_failure_types,
        "semantic_failures": semantic_failures,
        "attributed_semantic_failures": attributed_semantic,
        "unknown_semantic": semantic_labels.get(UNKNOWN_LABEL, 0),
        "semantic_errors": semantic_labels,
        # 预测命中 ambiguous 样本的另一条合法候选：只作观测，不改变 EX
        "ambiguous_intent_hits": attribution.get("ambiguous_intent", 0),
        "attribution": attribution,
        "attribution_by_category": _attribution_by_category(results),
        "attribution_by_operator": _attribution_by_operator(results),
        "expected_error": _expected_error_stats(results),
        "tokens": {**token_totals, "items": token_items},
        "by_category": _group_by(results, "category"),
        "by_difficulty": _group_by(results, "difficulty"),
        "by_split": _group_by(results, "split"),
        "by_scope": _group_by(results, "scope"),
        "by_table_count": _group_by_table_count(results),
        "by_operator": _group_by_operator(results),
        "by_ambiguity": _group_by_ambiguity(results),
    }
    return summary
