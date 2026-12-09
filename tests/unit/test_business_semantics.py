"""M1 业务口径文本的冻结哈希与泄漏审查。"""

from __future__ import annotations

import re

from sqlmate.agent.business_semantics import (
    BUSINESS_SEMANTICS,
    BUSINESS_SEMANTICS_VERSION,
    business_semantics_hash,
)

FROZEN_HASH = "30879f8f42169d8ba17cbb82387749ece200efe1d39ed6eb46c969975d2b3d8f"


def test_business_semantics_hash_is_frozen():
    assert BUSINESS_SEMANTICS_VERSION == "v2"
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
        "最近一单",
        "包含锚点事件",
        "明确截止时点",
        "不要自行补",
        "EXISTS",
        "订单粒度",
    ):
        assert keyword in text
