"""M2 澄清协议的冻结常量、校验分支与运行时泄漏边界。"""

from __future__ import annotations

import re
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest

from sqlmate.agent.clarify.protocol import (
    CLARIFICATION_PROTOCOL_VERSION,
    CLARIFICATION_SLOTS,
    ClarificationProtocolError,
    ClarificationSlot,
    build_question,
    clarification_protocol_hash,
    option_ids,
    parse_question,
)

FROZEN_PROTOCOL_HASH = "32a893806b0e018b98ea9ffd2db340b26f6eb83ea8d5b265031ed01037ef01ee"
AGENT_DIR = Path(__file__).resolve().parents[2] / "sqlmate" / "agent"


def canonical_payload(slot: ClarificationSlot) -> dict[str, Any]:
    question = build_question(slot)
    return {
        "slot": question.slot,
        "question": question.question,
        "options": [asdict(option) for option in question.options],
        "default_option_id": question.default_option_id,
    }


def test_protocol_is_frozen():
    assert CLARIFICATION_PROTOCOL_VERSION == "v1"
    assert CLARIFICATION_SLOTS == (
        "time_range",
        "sales_amount",
        "amount_basis",
        "aggregation_grain",
        "null_policy",
        "sales_volume",
    )
    assert clarification_protocol_hash() == FROZEN_PROTOCOL_HASH


def test_every_slot_has_valid_registry():
    for slot in CLARIFICATION_SLOTS:
        question = build_question(slot)
        ids = [option.id for option in question.options]
        assert 2 <= len(ids) <= 3
        assert len(set(ids)) == len(ids)
        assert question.default_option_id in ids
        assert question.question.strip().endswith("？")
        for option in question.options:
            assert option.label.strip()
            assert option.interpretation.strip()
        assert option_ids(slot) == tuple(ids)


def test_protocol_has_no_sample_or_sql_leakage():
    text = "".join(
        [
            CLARIFICATION_SLOTS.__repr__(),
            *(build_question(slot).question for slot in CLARIFICATION_SLOTS),
            *(
                option.label + option.interpretation
                for slot in CLARIFICATION_SLOTS
                for option in build_question(slot).options
            ),
        ]
    )
    assert not re.search(r"\b(?:clear|ambiguous|edge)_\d{3}\b", text)
    assert not re.search(r"\bSELECT\b[\s\S]*?\bFROM\b", text, re.IGNORECASE)
    assert not re.search(r"\b[0-9a-f]{32}\b", text)


def test_parse_accepts_canonical_payload():
    for slot in CLARIFICATION_SLOTS:
        parsed = parse_question(canonical_payload(slot))
        assert parsed.slot == slot
        assert parsed == build_question(slot)


def test_parse_allows_option_reordering_only():
    payload = canonical_payload("sales_volume")
    payload["options"] = list(reversed(payload["options"]))
    parsed = parse_question(payload)
    assert [option.id for option in parsed.options] == [
        "revenue",
        "order_count",
        "units",
    ]


def test_parse_rejects_unknown_slot():
    payload = canonical_payload("time_range")
    payload["slot"] = "positive_review_definition"
    with pytest.raises(ClarificationProtocolError, match="未知歧义槽位"):
        parse_question(payload)


def test_parse_rejects_empty_question():
    payload = canonical_payload("time_range")
    payload["question"] = "  "
    with pytest.raises(ClarificationProtocolError, match="question"):
        parse_question(payload)


def test_parse_rejects_option_count_out_of_range():
    payload = canonical_payload("time_range")
    payload["options"] = payload["options"][:1]
    with pytest.raises(ClarificationProtocolError, match="选项数量"):
        parse_question(payload)

    payload = canonical_payload("time_range")
    payload["options"] = payload["options"] * 2
    with pytest.raises(ClarificationProtocolError, match="选项数量"):
        parse_question(payload)


def test_parse_rejects_non_array_options():
    payload = canonical_payload("time_range")
    payload["options"] = {"id": "rolling_30d"}
    with pytest.raises(ClarificationProtocolError, match="options"):
        parse_question(payload)


def test_parse_rejects_duplicate_option_ids():
    payload = canonical_payload("sales_volume")
    payload["options"][1]["id"] = payload["options"][0]["id"]
    with pytest.raises(ClarificationProtocolError, match="重复"):
        parse_question(payload)


def test_parse_rejects_unregistered_option_id():
    payload = canonical_payload("sales_volume")
    payload["options"][2]["id"] = "gmv"
    with pytest.raises(ClarificationProtocolError, match="与协议不一致"):
        parse_question(payload)


def test_parse_rejects_missing_or_invalid_default():
    payload = canonical_payload("time_range")
    payload["default_option_id"] = None
    with pytest.raises(ClarificationProtocolError, match="default_option_id"):
        parse_question(payload)

    payload = canonical_payload("time_range")
    payload["default_option_id"] = "calendar_year"
    with pytest.raises(ClarificationProtocolError, match="default_option_id"):
        parse_question(payload)


def test_parse_rejects_malformed_option():
    payload = canonical_payload("time_range")
    payload["options"][0] = "rolling_30d"
    with pytest.raises(ClarificationProtocolError, match="选项必须是对象"):
        parse_question(payload)

@pytest.mark.parametrize("field", ["id", "label", "interpretation"])
@pytest.mark.parametrize("value", [None, 123, "", "  "])
def test_parse_rejects_invalid_option_field(field, value):
    payload = canonical_payload("time_range")
    payload["options"][0][field] = value
    with pytest.raises(ClarificationProtocolError, match=f"选项字段 {field}"):
        parse_question(payload)


def test_agent_runtime_does_not_read_eval_labels():
    pattern = re.compile(r"\.ambiguity\b|\buser_intent\b|\bcandidate_sqls\b")
    offenders = [
        path.name
        for path in AGENT_DIR.rglob("*.py")
        if pattern.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
