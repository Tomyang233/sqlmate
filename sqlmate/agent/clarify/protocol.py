"""M2 澄清协议（v1，冻结）：歧义槽位、固定选项与运行时校验。

运行时只依赖用户问题、schema 与业务口径；不读取评测样本的标注字段。
槽位、选项与默认项由 ``clarification_protocol_hash`` 锁定：改协议必须升级
``CLARIFICATION_PROTOCOL_VERSION``，并另起 M2 运行，不得覆盖旧产物。

评测侧把用户意图映射到选项 id 的逻辑放在 ``sqlmate.evaluation.clarify.clarify_oracle``，
生成链路不得导入该模块。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Literal, Mapping

ClarificationSlot = Literal[
    "time_range",
    "sales_amount",
    "amount_basis",
    "aggregation_grain",
    "null_policy",
    "sales_volume",
]

CLARIFICATION_PROTOCOL_VERSION = "v1"

CLARIFICATION_SLOTS: tuple[ClarificationSlot, ...] = (
    "time_range",
    "sales_amount",
    "amount_basis",
    "aggregation_grain",
    "null_policy",
    "sales_volume",
)

MIN_OPTIONS = 2
MAX_OPTIONS = 3


class ClarificationProtocolError(ValueError):
    """澄清协议不合法：槽位未知、选项越界、默认项缺失等。"""


@dataclass(frozen=True)
class ClarificationOption:
    id: str
    label: str
    interpretation: str
    sources: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        value: dict[str, Any] = {
            "id": self.id, "label": self.label, "interpretation": self.interpretation,
        }
        if self.sources:
            value["sources"] = list(self.sources)
        return value


@dataclass(frozen=True)
class ClarificationQuestion:
    slot: ClarificationSlot
    question: str
    options: tuple[ClarificationOption, ...]
    default_option_id: str


_QUESTIONS: dict[ClarificationSlot, str] = {
    "time_range": "「最近一个月」按哪种时间范围计算？",
    "sales_amount": "金额是否包含运费？",
    "amount_basis": "金额按商品价格还是支付金额统计？",
    "aggregation_grain": "先按订单汇总再统计，还是按明细记录直接统计？",
    "null_policy": "分类为空的记录是排除，还是单独归为 unknown？",
    "sales_volume": "「销量」按商品件数、订单数还是商品金额统计？",
}

_OPTIONS: dict[ClarificationSlot, tuple[ClarificationOption, ...]] = {
    "time_range": (
        ClarificationOption(
            id="rolling_30d",
            label="滚动 30 天",
            interpretation=(
                "从锚点向前 30 天计算；锚点为题目给定的截止时点，"
                "未给截止时点时取数据中对应事件的最晚时间"
            ),
        ),
        ClarificationOption(
            id="calendar_month",
            label="自然月",
            interpretation="按自然月或日历月边界计算，不使用固定 30 天",
        ),
    ),
    "sales_amount": (
        ClarificationOption(
            id="goods_only",
            label="只含商品金额",
            interpretation="金额只累计 order_items.price，不含运费",
        ),
        ClarificationOption(
            id="with_freight",
            label="含运费",
            interpretation="金额累计 order_items.price 与 order_items.freight_value",
        ),
    ),
    "amount_basis": (
        ClarificationOption(
            id="item_price",
            label="商品金额",
            interpretation="金额取 order_items.price，按商品明细口径统计",
        ),
        ClarificationOption(
            id="payment_value",
            label="支付金额",
            interpretation="金额取 order_payments.payment_value，按实际支付口径统计",
        ),
    ),
    "aggregation_grain": (
        ClarificationOption(
            id="row_level",
            label="按明细记录",
            interpretation="直接在明细粒度（商品行 / 支付行 / 评价行）统计，不先按订单聚合",
        ),
        ClarificationOption(
            id="order_first",
            label="先按订单聚合",
            interpretation="先按 order_id 聚合每单指标，再对订单等权统计",
        ),
    ),
    "null_policy": (
        ClarificationOption(
            id="exclude_null",
            label="排除 NULL",
            interpretation="分类字段为 NULL 的记录不参与分组与统计",
        ),
        ClarificationOption(
            id="include_unknown",
            label="归入 unknown",
            interpretation="分类字段为 NULL 的记录单独归为 unknown 分组并参与统计",
        ),
    ),
    "sales_volume": (
        ClarificationOption(
            id="units",
            label="商品件数",
            interpretation="按商品明细行计数，每行计 1 件",
        ),
        ClarificationOption(
            id="order_count",
            label="订单数",
            interpretation="按去重 order_id 计数",
        ),
        ClarificationOption(
            id="revenue",
            label="商品金额",
            interpretation="按 order_items.price 累计金额统计",
        ),
    ),
}

_DEFAULTS: dict[ClarificationSlot, str] = {
    "time_range": "rolling_30d",
    "sales_amount": "goods_only",
    "amount_basis": "item_price",
    "aggregation_grain": "order_first",
    "null_policy": "exclude_null",
    "sales_volume": "units",
}


def option_ids(slot: ClarificationSlot) -> tuple[str, ...]:
    """返回槽位内冻结的选项 id，顺序即展示顺序。"""
    return tuple(option.id for option in _OPTIONS[slot])


def build_question(slot: ClarificationSlot) -> ClarificationQuestion:
    """按协议常量构造一个澄清问题，不接受模型自定义选项。"""
    return ClarificationQuestion(
        slot=slot,
        question=_QUESTIONS[slot],
        options=_OPTIONS[slot],
        default_option_id=_DEFAULTS[slot],
    )


def parse_question(payload: Mapping[str, Any]) -> ClarificationQuestion:
    """校验并解析模型输出的澄清问题 JSON。

    只允许协议内的槽位与选项；字段缺失、选项数量越界、id 重复或默认项
    不在选项内都抛 ``ClarificationProtocolError``。
    """
    raw_slot = payload.get("slot")
    if not isinstance(raw_slot, str) or raw_slot not in CLARIFICATION_SLOTS:
        raise ClarificationProtocolError(f"未知歧义槽位: {raw_slot!r}")
    slot = raw_slot

    question = payload.get("question")
    if not isinstance(question, str) or not question.strip():
        raise ClarificationProtocolError("question 必须是非空字符串")

    raw_options = payload.get("options")
    if not isinstance(raw_options, (list, tuple)):
        raise ClarificationProtocolError("options 必须是数组")
    if not MIN_OPTIONS <= len(raw_options) <= MAX_OPTIONS:
        raise ClarificationProtocolError(
            f"选项数量必须在 {MIN_OPTIONS}～{MAX_OPTIONS} 之间，实际 {len(raw_options)}"
        )

    options = tuple(_parse_option(raw) for raw in raw_options)
    ids = [option.id for option in options]
    if len(set(ids)) != len(ids):
        raise ClarificationProtocolError(f"选项 id 重复: {ids}")

    expected = option_ids(slot)
    if set(ids) != set(expected):
        raise ClarificationProtocolError(
            f"选项与协议不一致: 期望 {list(expected)}，实际 {ids}"
        )

    default_option_id = payload.get("default_option_id")
    if not isinstance(default_option_id, str) or default_option_id not in ids:
        raise ClarificationProtocolError(
            f"default_option_id 必须来自选项: {default_option_id!r}"
        )

    return ClarificationQuestion(
        slot=slot,
        question=question,
        options=options,
        default_option_id=default_option_id,
    )


def clarification_protocol_hash() -> str:
    """协议正文的 sha256；用于在 run.json 中标识同一版澄清协议。"""
    payload = json.dumps(
        {
            "version": CLARIFICATION_PROTOCOL_VERSION,
            "slots": list(CLARIFICATION_SLOTS),
            "questions": {slot: _QUESTIONS[slot] for slot in CLARIFICATION_SLOTS},
            "options": {
                slot: [
                    {
                        "id": option.id,
                        "label": option.label,
                        "interpretation": option.interpretation,
                    }
                    for option in _OPTIONS[slot]
                ]
                for slot in CLARIFICATION_SLOTS
            },
            "defaults": {slot: _DEFAULTS[slot] for slot in CLARIFICATION_SLOTS},
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _parse_option(raw: Any) -> ClarificationOption:
    if not isinstance(raw, Mapping):
        raise ClarificationProtocolError(f"选项必须是对象: {raw!r}")
    values: dict[str, str] = {}
    for field in ("id", "label", "interpretation"):
        value = raw.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ClarificationProtocolError(f"选项字段 {field} 必须是非空字符串")
        values[field] = value
    return ClarificationOption(
        id=values["id"],
        label=values["label"],
        interpretation=values["interpretation"],
    )
