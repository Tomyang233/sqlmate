"""单题评测结果契约与首轮 / 终态字段读取。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .adjudication.attribution import Attribution

@dataclass
class EvalItem:
    """单题评测结果。

    failure_type 表示终态失败类型；失败分布以 attempts[0] 为准，
    attribution 保留首轮归因，供落盘与兼容使用。
    """

    id: str
    question: str
    gold_sql: str
    category: str = ""
    difficulty: str | None = None
    split: str | None = None
    scope: str = "global"
    expected_error: str | None = None
    ambiguity_slot: str | None = None  # 仅 ambiguous 样本有值，供按歧义类型切片
    tables: tuple[str, ...] = ()
    operators: tuple[str, ...] = ()
    predicted_sql: str = ""
    execution_ok: bool = False
    ex: bool = False
    error_code: str | None = None
    error_message: str | None = None
    latency_s: float = 0.0
    raw_output: str = ""
    raw_truncated: bool = False
    result_hash: str = ""
    result_row_count: int = 0
    result_truncated: bool = False
    gold_result_hash: str = ""
    gold_row_count: int = 0
    gold_truncated: bool = False
    failure_type: str | None = None
    attribution: Attribution | None = None
    tokens: dict[str, int] | None = None
    # 终态取自第几次 attempt（1-based）；单轮恒为 1，澄清回退时也为 1。
    # 落盘进 clarify.final_turn，item_from_record 据此选 attempt，避免误取最后一轮。
    final_turn: int = 1
    attempts: list[dict[str, Any]] = field(default_factory=list)
    # M2 澄清轨迹摘录：summarize 与续跑共用 item 作为唯一内存事实。
    # 非澄清 run 全部为 None，落盘时 clarify 块只有 final_turn。
    clarify_detection: dict[str, Any] | None = None
    oracle_outcome: str | None = None
    asked_slot: str | None = None
    terminated_reason: str | None = None
    max_turns: int | None = None
    # M3 自修复轨迹摘录：summarize 与续跑共用 item 作为唯一内存事实。
    # 非修复 run（repair 关闭）为 None；修复 run 始终有值，未触发时 triggered=False。
    # 含触发/停止原因/首轮错误码/恢复与 EX 修复标记，以及首轮/修复轮/总分层成本；
    # 错误码转移与 SQL 序列直接读 attempts，不另存一份。
    repair: dict[str, Any] | None = None


def first_attempt_attribution(item: EvalItem) -> dict[str, Any] | None:
    """首轮归因是语义分布的唯一来源，不依赖自修复后的终态。"""
    if not item.attempts:
        return item.attribution.to_dict() if item.attribution is not None else None
    attribution = item.attempts[0].get("attribution")
    return attribution if isinstance(attribution, dict) else None


def first_attempt_failure_type(item: EvalItem) -> str | None:
    if not item.attempts:
        return item.failure_type
    attribution = item.attempts[0].get("attribution")
    if not isinstance(attribution, dict):
        return None
    failure_type = attribution.get("failure_type")
    return str(failure_type) if failure_type else None


def first_attempt_label(item: EvalItem) -> str | None:
    attribution = first_attempt_attribution(item)
    if attribution is None:
        return None
    label = attribution.get("label")
    return str(label) if label else None


def expected_error_hit(
    error_code: str | None, expected_error: str | None
) -> bool | None:
    """实际错误码是否命中预期错误码；没有预期错误码时返回 None。"""
    if not expected_error:
        return None
    return error_code == expected_error
