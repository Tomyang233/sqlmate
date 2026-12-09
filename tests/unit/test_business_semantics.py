"""M1 业务口径文本的冻结哈希与泄漏审查。"""

from __future__ import annotations

import re

from sqlmate.agent.business_semantics import (
    BUSINESS_SEMANTICS,
    BUSINESS_SEMANTICS_VERSION,
    business_semantics_hash,
)

FROZEN_HASH = "f21fcc26eb0fc5d3f9414076609e2202f7351056d84c9e97d03c779c934d5f61"


def test_business_semantics_hash_is_frozen():
    assert BUSINESS_SEMANTICS_VERSION == "v1"
    assert business_semantics_hash() == FROZEN_HASH


def test_business_semantics_hash_tracks_text():
    assert business_semantics_hash("口径") != FROZEN_HASH
    assert business_semantics_hash(BUSINESS_SEMANTICS) == FROZEN_HASH


def test_business_semantics_has_no_sample_or_answer_leakage():
    text = BUSINESS_SEMANTICS
    assert not re.search(r"\b(?:clear|ambiguous|edge)_\d{3}\b", text)
    assert not re.search(r"\b[0-9a-f]{32}\b", text)
    assert not re.search(r"\bSELECT\b[\s\S]*?\bFROM\b", text, re.IGNORECASE)
    for forbidden in ("gold", "candidate", "data/eval", "brinquedos", "customer_unique_id"):
        assert forbidden not in text


def test_business_semantics_covers_frozen_rule_groups():
    text = BUSINESS_SEMANTICS
    for keyword in (
        "未明确要求按订单状态筛选",
        "按签收时间是否为空判断",
        "缺失分类不参与排名",
        "0～1",
        ">= start AND < end",
        "EXISTS",
        "订单粒度",
    ):
        assert keyword in text
