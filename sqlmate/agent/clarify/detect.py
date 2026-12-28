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
from sqlmate.execution.sandbox import ExecKwargs, SandboxResult, execute_sql
from sqlmate.observability.model_http import model_http_phase
from sqlmate.llm import create_chat_model
from sqlmate.agent.clarify.protocol import (
    CLARIFICATION_SLOTS,
    ClarificationSlot,
    build_question,
)
from sqlmate.agent.generate import content_to_text, extract_token_usage, generate_sql

DETECTION_VERSION = "v2"

_SLOT_CUES: dict[ClarificationSlot, tuple[str, ...]] = {
    "time_range": ("最近", "近一个月", "近 30", "过去", "本月", "这周", "上个月"),
    "sales_amount": ("销售额", "金额", "总额", "营收", "收入", "交易额", "客单"),
    "amount_basis": (
        "销售额",
        "金额",
        "总额",
        "营收",
        "收入",
        "交易额",
        "交易金额",
        "成交金额",
        "客单",
    ),
    "aggregation_grain": (
        "每单",
        "每笔",
        "人均",
        "客单",
        "评分",
        "分期",
        "运费",
        "订单",
        "支付",
        "评价",
    ),
    "null_policy": (),
    "sales_volume": ("销量", "卖", "件数", "多少件", "订单数", "多少笔", "最多", "最好"),
}

_EXPLICIT_RESOLUTION: dict[ClarificationSlot, tuple[str, ...]] = {
    "time_range": ("滚动", "自然月", "日历月"),
    "sales_amount": ("含运费", "不含运费", "加运费", "运费"),
    "amount_basis": ("支付金额", "支付总额", "payment_value", "商品价格", "item_price"),
    "aggregation_grain": (
        "按订单",
        "按明细",
        "按记录",
        "逐条",
        "逐行",
        "每笔订单",
        "每单",
        "多少笔",
        "订单数",
    ),
    "null_policy": (
        "排除空",
        "排除 null",
        "非空",
        "不为 null",
        "非 null",
        "归为 unknown",
        "归入 unknown",
        "归入unknown",
        "unknown",
        "单独成组",
        "按其他类型处理",
        "有品类名",
    ),
    "sales_volume": (
        "商品件数",
        "件数",
        "订单数",
        "多少个订单",
        "多少笔",
        "订单有多少",
        "商品金额",
        "按订单去重",
    ),
}

CLASSIFIER_SYSTEM_PROMPT = """你是 Text-to-SQL 系统的歧义检测器。根据示例判断问题应命中哪个槽位，或 abstain。
槽位：time_range、sales_amount、amount_basis、aggregation_grain、null_policy、sales_volume。
只有当问题确实没有给出该维度口径、且不同解释会得到不同结果时才选槽位；问题已明确则 abstain。
优先选择问题尚未明确口径的维度；如果首选维度在问题里已经明确，改选另一个未明确且会改变结果的维度。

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
问题：把我每笔订单的交易金额列出来。
{"slot":"amount_basis"}
问题：平台上商品运费的平均水平是多少？
{"slot":"aggregation_grain"}
问题：平均分期数是多少？
{"slot":"aggregation_grain"}

只输出一行 JSON：{"slot":"<槽位名>"} 或 {"slot":"abstain"}。
"""

# 首轮命中的槽位已被问题显式明确时，再给分类器一次机会改选其它未明确维度；
# 只重试一次，避免把显式问题拉回追问。
CLASSIFIER_RETRY_PROMPT = """你是 Text-to-SQL 系统的歧义检测器。用户问题已经明确「{slot}」维度的口径，不能再追问该维度。
槽位：time_range、sales_amount、amount_basis、aggregation_grain、null_policy、sales_volume。
请判断是否还存在其它未明确、且不同解释会得到不同结果的维度；没有就 abstain。
只能选择「{slot}」以外的槽位。
提示：
- 「每笔 / 每单 / 先按订单汇总 / 按明细」说明聚合粒度已明确，不要再选 aggregation_grain；
  此时若金额来源未说明（商品价格还是支付金额），应改选 amount_basis。
- 「非空 / 排除空值 / 归为 unknown / 按其他类型处理」说明 NULL 口径已明确。
只输出一行 JSON：{{"slot":"<槽位名>"}} 或 {{"slot":"abstain"}}。
"""

# 候选 SQL 必须落实所选口径，否则两个选项会生成同一条 SQL，分歧检测失效。
# 指令按 option_id 逐项下发，**不能把同槽位所有选项的口径都塞进每个候选 prompt**，
# 否则模型会忽略当前选项、退回同一个默认口径。
_CANDIDATE_INSTRUCTIONS: dict[ClarificationSlot, dict[str, str]] = {
    "time_range": {
        "rolling_30d": (
            "时间下界用锚点向前 interval '30 days'，不要用自然月边界。"
            "题目明确截止时点时，用该时点同时计算下界和排他的上界，不要用数据最晚时间替换锚点。"
            "未给截止时点时，默认用数据中对应业务事件的最晚时间作为锚点，并包含锚点事件。"
        ),
        "calendar_month": (
            "时间下界用 date_trunc('month', 锚点) 或当月 1 日零点，不要用固定的 30 天；"
            "题目给了截止时点时以它为锚点，不要改用数据中的最大值。"
        ),
    },
    "aggregation_grain": {
        "row_level": "直接在明细行上聚合，不要先按 order_id 汇总。",
        "order_first": (
            "必须用 CTE 或子查询先按 order_id 汇总，再在外层对订单等权统计。"
        ),
    },
    "amount_basis": {
        "item_price": (
            "金额取 order_items.price；订单范围保持不变，用 LEFT JOIN 保留没有商品明细的订单，"
            "只改变金额来源。禁止改用 payment_value 或累加 freight_value。"
        ),
        "payment_value": (
            "金额取 order_payments.payment_value；订单范围保持不变，用 LEFT JOIN 保留没有支付记录的订单，"
            "只改变金额来源。禁止改用 order_items.price 或累加 freight_value。"
        ),
    },
    "sales_amount": {
        "goods_only": "金额只累计 order_items.price，不加 freight_value。",
        "with_freight": "金额累计 order_items.price 与 freight_value。",
    },
    "sales_volume": {
        "units": "销量用 COUNT(*) 统计商品明细行数。",
        "order_count": "销量用 COUNT(DISTINCT order_id) 统计订单数。",
        "revenue": "销量用 SUM(order_items.price) 统计商品金额。",
    },
    "null_policy": {
        "exclude_null": "分组前用 WHERE ... IS NOT NULL 排除空值。",
        "include_unknown": "用 COALESCE(..., 'unknown') 把空值单独归组。",
    },
}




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


@model_http_phase("clarification")
def detect_ambiguity(
    question: str,
    *,
    classifier: Any | None = None,
    sql_model: Any | None = None,
    business_semantics: bool = False,
    customer_unique_id: str | None = None,
    statement_timeout_ms: int | None = None,
    max_rows: int | None = None,
) -> DetectionResult:
    """检测问题是否需要澄清；任何异常都降级为不追问。

    ``statement_timeout_ms`` / ``max_rows`` 仅在线服务层覆盖沙箱默认；评测链路
    不传，保持既有执行口径不变。
    """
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

    calls = 1
    slot, reason = parse_slot_decision(raw)
    if slot is not None and _explicitly_resolved(slot, question):
        # 首选槽位已被问题显式明确：再问一次，只接受其它未明确且受支持的槽位。
        first_slot = slot
        try:
            retry_started = time.perf_counter()
            retry_response = classifier.invoke(
                [
                    SystemMessage(
                        content=CLASSIFIER_RETRY_PROMPT.format(slot=first_slot)
                    ),
                    HumanMessage(content=build_classifier_prompt(question)),
                ]
            )
            classifier_latency += time.perf_counter() - retry_started
        except Exception as exc:
            return DetectionResult(
                slot=None,
                reason=f"classifier_retry_error: {type(exc).__name__}",
                classifier_raw=raw,
                classifier_latency_s=classifier_latency,
                calls=calls + 1,
                latency_s=time.perf_counter() - started,
                tokens=tokens,
            )

        calls += 1
        _merge_tokens(tokens, extract_token_usage(retry_response))
        retry_raw = content_to_text(retry_response.content)
        retry_slot, _ = parse_slot_decision(retry_raw)
        if (
            retry_slot is not None
            and retry_slot != first_slot
            and not _explicitly_resolved(retry_slot, question)
            and _slot_supported(retry_slot, question)
        ):
            slot, reason = retry_slot, "slot_detected_after_explicit"
            raw = retry_raw
        else:
            slot, reason = None, "explicitly_resolved"
    elif slot is not None and not _slot_supported(slot, question):
        slot, reason = None, "unsupported_slot"
    if slot is None:
        return DetectionResult(
            slot=None,
            reason=reason,
            classifier_raw=raw,
            classifier_latency_s=classifier_latency,
            calls=calls,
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
    exec_kwargs: ExecKwargs = {}
    if statement_timeout_ms is not None:
        exec_kwargs["statement_timeout_ms"] = statement_timeout_ms
    if max_rows is not None:
        exec_kwargs["max_rows"] = max_rows
    for option in options:
        guidance = _CANDIDATE_INSTRUCTIONS.get(slot, {}).get(option.id, "")
        try:
            generation = generate_sql(
                question,
                sql_model,
                customer_unique_id=customer_unique_id,
                business_semantics=business_semantics,
                clarification=(
                    f"{option.interpretation}。{guidance}"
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
        result = execute_sql(generation.sql, **exec_kwargs)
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
