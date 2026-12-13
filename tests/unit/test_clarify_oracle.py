"""M2 用户模拟器意图映射：覆盖、优先级与冻结值。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sqlmate.agent.clarify.protocol import (
    CLARIFICATION_SLOTS,
    ClarificationProtocolError,
    option_ids,
)
from sqlmate.evaluation.clarify.clarify_oracle import (
    INTENT_MAPPING_VERSION,
    intent_mapping_hash,
    resolve_intent_option,
)

FROZEN_MAPPING_HASH = "920a59092734bb76c4a88adadadcfb4f640a2036f213d966f2a79e5b2889c0be"
GOLD_PATH = Path(__file__).resolve().parents[2] / "data" / "eval" / "gold.json"

# 阶段 4.0 分诊结论：A1.1 剩余失败中由 M2 承接的 11 条。
TARGET_SET: dict[str, tuple[str, str]] = {
    "ambiguous_005": ("sales_volume", "units"),
    "ambiguous_006": ("amount_basis", "payment_value"),
    "ambiguous_011": ("time_range", "rolling_30d"),
    "ambiguous_012": ("time_range", "rolling_30d"),
    "ambiguous_014": ("time_range", "rolling_30d"),
    "ambiguous_023": ("sales_amount", "goods_only"),
    "ambiguous_024": ("sales_amount", "goods_only"),
    "ambiguous_027": ("amount_basis", "item_price"),
    "ambiguous_031": ("amount_basis", "item_price"),
    "ambiguous_038": ("aggregation_grain", "order_first"),
    "ambiguous_048": ("null_policy", "exclude_null"),
}


def dev_ambiguous() -> list[dict[str, object]]:
    items = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    return [
        item
        for item in items
        if item["category"] == "ambiguous" and item["split"] == "dev"
    ]


def test_intent_mapping_is_frozen():
    assert INTENT_MAPPING_VERSION == "v1"
    assert intent_mapping_hash() == FROZEN_MAPPING_HASH


def test_mapping_targets_are_registered_options():
    for slot in CLARIFICATION_SLOTS:
        known = set(option_ids(slot))
        resolved_ids: set[str] = set()
        for item in dev_ambiguous():
            ambiguity = item["ambiguity"]
            assert isinstance(ambiguity, dict)
            if ambiguity.get("slot") != slot:
                continue
            resolved = resolve_intent_option(slot, str(ambiguity["user_intent"]))
            assert resolved in known
            resolved_ids.add(str(resolved))
        assert resolved_ids


def test_target_set_resolves_to_frozen_options():
    samples = {str(item["id"]): item for item in dev_ambiguous()}
    for sample_id, (slot, expected) in TARGET_SET.items():
        ambiguity = samples[sample_id]["ambiguity"]
        assert isinstance(ambiguity, dict)
        assert ambiguity["slot"] == slot
        assert resolve_intent_option(slot, str(ambiguity["user_intent"])) == expected


def test_all_dev_intents_in_scope_resolve():
    for item in dev_ambiguous():
        ambiguity = item["ambiguity"]
        assert isinstance(ambiguity, dict)
        slot = str(ambiguity["slot"])
        if slot not in CLARIFICATION_SLOTS:
            continue
        assert resolve_intent_option(slot, str(ambiguity["user_intent"])) is not None


def test_unmatched_intent_returns_none():
    assert resolve_intent_option("time_range", "看情况") is None


def test_unknown_slot_raises():
    with pytest.raises(ClarificationProtocolError, match="未知歧义槽位"):
        resolve_intent_option("positive_review_definition", "排除 NULL")


def test_whitespace_is_normalized():
    assert resolve_intent_option("time_range", "近 30 天 滚动窗口") == "rolling_30d"


def test_negated_freight_wins_over_plain_alias():
    assert resolve_intent_option("sales_amount", "商品金额，不含运费") == "goods_only"
    assert resolve_intent_option("sales_amount", "商品金额加运费") == "with_freight"


def test_order_first_takes_priority_over_row_aliases():
    intent = "先求每个订单的平均分期数，再对所有订单等权求平均"
    assert resolve_intent_option("aggregation_grain", intent) == "order_first"
