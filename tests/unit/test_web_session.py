"""阶段 6.0 进程内会话与 SSE 序列化。"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal

from sqlmate.agent.clarify.detect import DetectionResult
from sqlmate.agent.clarify.protocol import build_question
from sqlmate.execution.sandbox import SandboxResult
from sqlmate.web.sessions.session import PendingClarification, SessionStore
from sqlmate.web.stream import result_payload, sse_comment, sse_event


def test_ensure_creates_and_reuses_session():
    store = SessionStore()
    session = store.ensure()
    assert session.session_id
    assert store.ensure(session.session_id) is session


def test_client_session_id_is_respected_when_valid():
    store = SessionStore()
    session = store.ensure("demo-123")
    assert session.session_id == "demo-123"
    assert store.get("demo-123") is session


def test_invalid_session_id_is_replaced():
    store = SessionStore()
    session = store.ensure("bad id with spaces!" * 10)
    assert session.session_id != "bad id with spaces!" * 10
    assert len(session.session_id) <= 64


def test_expired_session_is_pruned():
    now = [1000.0]
    store = SessionStore(ttl_s=10.0, clock=lambda: now[0])
    session = store.ensure("a")
    now[0] += 5
    assert store.get("a") is session
    now[0] += 11
    assert store.get("a") is None


def test_capacity_evicts_least_recent_session():
    now = [1000.0]
    store = SessionStore(max_sessions=2, clock=lambda: now[0])
    store.ensure("a")
    now[0] += 1
    store.ensure("b")
    now[0] += 1
    store.ensure("c")
    assert store.get("a") is None
    assert store.get("b") is not None
    assert store.get("c") is not None


def test_history_is_capped():
    store = SessionStore(max_history=2)
    session = store.ensure()
    for index in range(4):
        store.add_history(session, {"index": index})
    assert store.history(session) == [{"index": 2}, {"index": 3}]


def test_pending_clarification_roundtrip():
    store = SessionStore()
    session = store.ensure()
    question = build_question("sales_amount")
    detection = DetectionResult(slot="sales_amount", divergent=True, reason="divergent")
    pending = PendingClarification.from_question(question, detection)
    store.set_pending(session, pending)
    stored = store.pending(session)
    assert stored is not None
    assert stored.slot == "sales_amount"
    assert stored.detection is detection
    assert {option["id"] for option in stored.to_dict()["options"]} == {
        "goods_only",
        "with_freight",
    }
    store.set_pending(session, None)
    assert store.pending(session) is None


def test_sse_event_carries_session_id_and_json():
    frame = sse_event("phase", {"session_id": "abc", "phase": "GENERATING"})
    assert frame.startswith("event: phase\n")
    assert frame.endswith("\n\n")
    data_line = [line for line in frame.splitlines() if line.startswith("data:")][0]
    assert json.loads(data_line[5:])["session_id"] == "abc"


def test_sse_comment_frame_has_no_event():
    assert sse_comment() == ": keep-alive\n\n"


def test_result_payload_converts_rows_to_json_values():
    execution = SandboxResult(
        ok=True,
        columns=["month", "amount"],
        rows=[(datetime(2020, 1, 1), Decimal("1.5"))],
        row_count=1,
        elapsed_ms=12.0,
    )
    payload = result_payload(execution)
    assert payload["rows"] == [["2020-01-01", 1.5]]
    assert payload["elapsed_ms"] == 12.0
    json.dumps(payload)
