"""M2 盲检测（候选 SQL 分歧法）。

先用 ``fast`` 角色判断问题可能命中哪个冻结歧义槽位；命中后按槽位内每个选项
**逐个显式构造 prompt** 生成候选 SQL，全部经沙箱执行后两两比较结果集：

- 全部等价 → 判为非歧义，不追问；
- 至少一组不等 → 判为歧义，记录分歧选项对；
- 任一候选生成或执行失败 → 保守放弃追问（abstain）。

检测只读用户问题、schema 与业务口径；不读取评测样本的标注字段。候选 SQL
只用于分歧判定，不进入后续生成 prompt。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Mapping

from langchain_core.messages import HumanMessage, SystemMessage

from sqlmate.evaluation.adjudication.compare import compare_result_sets
from sqlmate.execution.sandbox import SandboxResult, execute_sql
from sqlmate.llm import create_chat_model
from sqlmate.agent.clarify.protocol import (
    CLARIFICATION_SLOTS,
    ClarificationSlot,
    build_question,
)
from sqlmate.agent.generate import content_to_text, extract_token_usage, generate_sql

DETECTION_VERSION = "v1"

_SLOT_CUES: dict[ClarificationSlot, tuple[str, ...]] = {
    "time_range": ("最近", "近一个月", "近 30", "过去", "本月", "这周", "上个月"),
    "sales_amount": ("销售额", "金额", "总额", "营收", "收入", "交易额", "客单"),
    "amount_basis": ("销售额", "金额", "总额", "营收", "收入", "交易额", "客单"),
    "aggregation_grain": ("平均", "每单", "每笔", "人均", "客单", "评分", "分期"),
    "null_policy": (),
    "sales_volume": ("销量", "卖", "件数", "多少件", "订单数", "多少笔", "最多", "最好"),
}

_EXPLICIT_RESOLUTION: dict[ClarificationSlot, tuple[str, ...]] = {
    "time_range": ("滚动", "自然月", "日历月"),
    "sales_amount": ("含运费", "不含运费", "加运费", "运费"),
    "amount_basis": ("支付金额", "支付总额", "payment_value", "商品价格", "item_price"),
    "aggregation_grain": ("按订单", "按明细", "按记录", "逐条", "逐行", "每笔订单", "每单"),
    "null_policy": ("排除空", "排除 null", "归为 unknown", "单独成组", "有品类名"),
    "sales_volume": (
        "商品件数",
        "件数",
        "订单数",
        "多少个订单",
        "订单有多少",
        "商品金额",
        "按订单去重",
    ),
}

CLASSIFIER_SYSTEM_PROMPT = """你是 Text-to-SQL 系统的歧义检测器。根据示例判断问题应命中哪个槽位，或 abstain。
槽位：time_range、sales_amount、amount_basis、aggregation_grain、null_policy、sales_volume。
只有当问题确实没有给出该维度口径、且不同解释会得到不同结果时才选槽位；问题已明确则 abstain。

示例：
问题：过去一个月里下单的用户有多少？
{"slot":"time_range"}
问题：哪个品类的销售额最高？
{"slot":"sales_amount"}
问题：这件商品的支付总额是多少？
{"slot":"abstain"}
问题：哪个卖家的销量最好？
{"slot":"sales_volume"}
问题：各地区的平均成交金额是多少？
{"slot":"amount_basis"}
问题：截至上月底，最近一个月平均每单花了多少钱？
{"slot":"time_range"}
问题：按月统计每个月的成交金额。
{"slot":"sales_amount"}
问题：统计每个商品品类卖出多少件，并列出所有品类。
{"slot":"null_policy"}
问题：按商品件数统计，排名前五的品类是什么？
{"slot":"abstain"}
问题：一共有多少个订单？
{"slot":"abstain"}
问题：评价的平均分是多少？
{"slot":"aggregation_grain"}
问题：用信用卡付过款的订单有多少？
{"slot":"abstain"}

只输出一行 JSON：{"slot":"<槽位名>"} 或 {"slot":"abstain"}。
"""


@dataclass(frozen=True)
class Candidate:
    """一个选项解释下生成的候选 SQL 及其执行结果。"""

    option_id: str
    sql: str
    result: SandboxResult
    latency_s: float = 0.0
    tokens: dict[str, int] | None = None


@dataclass(frozen=True)
class DivergentPair:
    left: str
    right: str
    reason: str


@dataclass(frozen=True)
class DetectionResult:
    """检测结论；``divergent`` 为 True 时才需要进入追问。"""

    slot: ClarificationSlot | None
    candidates: tuple[Candidate, ...] = ()
    divergent: bool = False
    divergent_pairs: tuple[DivergentPair, ...] = ()
    reason: str = ""
    classifier_raw: str = ""
    classifier_latency_s: float = 0.0
    calls: int = 0
    latency_s: float = 0.0
    tokens: dict[str, int] = field(
        default_factory=lambda: {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    )

    @property
    def should_clarify(self) -> bool:
        return self.divergent

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": DETECTION_VERSION,
            "slot": self.slot,
            "candidates": [
                {
                    "option_id": candidate.option_id,
                    "sql": candidate.sql,
                    "execution_ok": candidate.result.ok,
                    "error_code": candidate.result.error_code,
                    "row_count": candidate.result.row_count,
                    "latency_s": round(candidate.latency_s, 3),
                    "tokens": candidate.tokens,
                }
                for candidate in self.candidates
            ],
            "divergent": self.divergent,
            "divergent_pairs": [
                {"left": pair.left, "right": pair.right, "reason": pair.reason}
                for pair in self.divergent_pairs
            ],
            "reason": self.reason,
            "calls": self.calls,
            "latency_s": round(self.latency_s, 3),
            "tokens": self.tokens,
        }


def build_classifier_prompt(question: str) -> str:
    return f"### 用户问题\n{question}"


def parse_slot_decision(text: str) -> tuple[ClarificationSlot | None, str]:
    """解析分类器输出；返回 ``(slot, reason)``，slot 为 None 表示不追问。"""
    payload = _extract_json_object(text)
    if payload is None:
        return None, "classifier_unparseable"
    slot = payload.get("slot")
    if slot == "abstain":
        return None, "classifier_abstain"
    if isinstance(slot, str) and slot in CLARIFICATION_SLOTS:
        return slot, "slot_detected"
    return None, "classifier_invalid_slot"


def detect_ambiguity(
    question: str,
    *,
    classifier: Any | None = None,
    sql_model: Any | None = None,
    business_semantics: bool = False,
    customer_unique_id: str | None = None,
) -> DetectionResult:
    """检测问题是否需要澄清；任何异常都降级为不追问。"""
    started = time.perf_counter()
    tokens = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}

    if classifier is None:
        classifier = create_chat_model(
            role="fast",
            streaming=False,
            enable_thinking=False,
            temperature=0.0,
        )

    classifier_started = time.perf_counter()
    try:
        response = classifier.invoke(
            [
                SystemMessage(content=CLASSIFIER_SYSTEM_PROMPT),
                HumanMessage(content=build_classifier_prompt(question)),
            ]
        )
    except Exception as exc:  # 分类调用失败不阻断主链路
        return DetectionResult(
            slot=None,
            reason=f"classifier_error: {type(exc).__name__}",
            calls=1,
            latency_s=time.perf_counter() - started,
            tokens=tokens,
        )
    classifier_latency = time.perf_counter() - classifier_started
    raw = content_to_text(response.content)
    _merge_tokens(tokens, extract_token_usage(response))

    slot, reason = parse_slot_decision(raw)
    if slot is not None:
        if _explicitly_resolved(slot, question):
            slot, reason = None, "explicitly_resolved"
        elif not _slot_supported(slot, question):
            slot, reason = None, "unsupported_slot"
    if slot is None:
        return DetectionResult(
            slot=None,
            reason=reason,
            classifier_raw=raw,
            classifier_latency_s=classifier_latency,
            calls=1,
            latency_s=time.perf_counter() - started,
            tokens=tokens,
        )

    if sql_model is None:
        sql_model = create_chat_model(
            role="sql",
            streaming=False,
            enable_thinking=False,
            temperature=0.0,
        )

    options = build_question(slot).options
    candidates: list[Candidate] = []
    calls = 1
    for option in options:
        try:
            generation = generate_sql(
                question,
                sql_model,
                customer_unique_id=customer_unique_id,
                business_semantics=business_semantics,
                clarification=(
                    f"{option.interpretation}。"
                    "只按该口径解释问题，输出列与问题要求保持一致，不要额外增加列。"
                ),
            )
        except Exception as exc:
            return DetectionResult(
                slot=slot,
                candidates=tuple(candidates),
                reason=f"candidate_generation_failed: {type(exc).__name__}",
                classifier_raw=raw,
                classifier_latency_s=classifier_latency,
                calls=calls + 1,
                latency_s=time.perf_counter() - started,
                tokens=tokens,
            )

        calls += 1
        _merge_tokens(tokens, generation.tokens)
        result = execute_sql(generation.sql)
        candidates.append(
            Candidate(
                option_id=option.id,
                sql=generation.sql,
                result=result,
                latency_s=generation.latency_s,
                tokens=generation.tokens,
            )
        )

    failed = [candidate for candidate in candidates if not candidate.result.ok]
    if failed:
        return DetectionResult(
            slot=slot,
            candidates=tuple(candidates),
            reason="candidate_execution_failed",
            classifier_raw=raw,
            classifier_latency_s=classifier_latency,
            calls=calls,
            latency_s=time.perf_counter() - started,
            tokens=tokens,
        )

    pairs: list[DivergentPair] = []
    for index, left in enumerate(candidates):
        for right in candidates[index + 1 :]:
            comparison = compare_result_sets(
                left.result.columns,
                left.result.rows,
                right.result.columns,
                right.result.rows,
            )
            if not comparison.equal:
                pairs.append(
                    DivergentPair(
                        left=left.option_id,
                        right=right.option_id,
                        reason=comparison.reason,
                    )
                )

    return DetectionResult(
        slot=slot,
        candidates=tuple(candidates),
        divergent=bool(pairs),
        divergent_pairs=tuple(pairs),
        reason="divergent" if pairs else "all_equal",
        classifier_raw=raw,
        classifier_latency_s=classifier_latency,
        calls=calls,
        latency_s=time.perf_counter() - started,
        tokens=tokens,
    )


def _explicitly_resolved(slot: ClarificationSlot, question: str) -> bool:
    """问题已明确该维度口径时否决分类器结果；固定词表，不做概率阈值。"""
    text = question.lower()
    return any(marker in text for marker in _EXPLICIT_RESOLUTION[slot])


def _slot_supported(slot: ClarificationSlot, question: str) -> bool:
    """分类器所选槽位必须在问题里有对应线索，否则视为误判不追问。"""
    cues = _SLOT_CUES[slot]
    if not cues:
        return True
    text = question.lower()
    return any(cue in text for cue in cues)


def _extract_json_object(text: str) -> Mapping[str, Any] | None:
    text = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.IGNORECASE | re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        payload = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, Mapping) else None


def _merge_tokens(total: dict[str, int], tokens: dict[str, int] | None) -> None:
    if not tokens:
        return
    for key in total:
        total[key] += int(tokens.get(key) or 0)
