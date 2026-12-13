"""M2 用户模拟器的确定性意图映射（仅评测侧使用）。

把评测样本的 ``ambiguity.user_intent`` 映射到澄清协议内的选项 id，供脚本化
用户模拟器、计分与离线校准读取。生成链路不得导入本模块。
"""

from __future__ import annotations

import hashlib
import json

from sqlmate.agent.clarify.protocol import (
    CLARIFICATION_SLOTS,
    ClarificationProtocolError,
    ClarificationSlot,
)

INTENT_MAPPING_VERSION = "v1"

_INTENT_ALIASES: dict[ClarificationSlot, tuple[tuple[str, tuple[str, ...]], ...]] = {
    "time_range": (
        ("rolling_30d", ("30天", "滚动")),
        ("calendar_month", ("自然月", "日历月", "一个月", "月份边界")),
    ),
    "sales_amount": (
        ("goods_only", ("不含运费",)),
        ("with_freight", ("含运费", "加运费", "运费")),
    ),
    "amount_basis": (
        ("item_price", ("商品价格", "商品金额", "商品明细金额", "price")),
        ("payment_value", ("支付金额", "payment_value", "支付流水", "实际支付")),
    ),
    "aggregation_grain": (
        ("order_first", ("先按订单", "先求每个订单", "再对所有订单等权", "按订单聚合")),
        ("row_level", ("逐条", "逐行", "按评价记录", "按支付记录", "明细行", "按记录")),
    ),
    "null_policy": (
        ("exclude_null", ("排除", "不参与", "剔除")),
        ("include_unknown", ("unknown", "归入", "单独成组")),
    ),
    "sales_volume": (
        ("units", ("件数", "件商品", "明细行")),
        ("order_count", ("订单数", "去重订单")),
        ("revenue", ("商品金额", "销售额", "sum(price)")),
    ),
}


def resolve_intent_option(slot: str, user_intent: str) -> str | None:
    """返回与用户意图匹配的选项 id；无法唯一匹配时返回 None，不猜默认项。"""
    if slot not in CLARIFICATION_SLOTS:
        raise ClarificationProtocolError(f"未知歧义槽位: {slot!r}")

    normalized = "".join(user_intent.split()).lower()
    for option_id, aliases in _INTENT_ALIASES[slot]:
        if any(alias in normalized for alias in aliases):
            return option_id
    return None


def intent_mapping_hash() -> str:
    """意图映射表的 sha256；与协议正文分开版本化。"""
    payload = json.dumps(
        {
            "version": INTENT_MAPPING_VERSION,
            "aliases": {
                slot: [[option_id, list(aliases)] for option_id, aliases in rules]
                for slot, rules in _INTENT_ALIASES.items()
            },
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
