"""阶段 6.0 会话入口：SSE 事件契约与澄清续跑。"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from sqlmate.agent.clarify.detect import DetectionResult
from sqlmate.agent.clarify.loop import (
    TERM_DEGRADED,
    TERM_NO_CLARIFY,
    ClarifyResult,
    ClarifyTurn,
)
from sqlmate.agent.clarify.protocol import build_question
from sqlmate.agent.state import AgentPhase
from sqlmate.execution.sandbox import SandboxResult
from sqlmate.web import app as app_module


@pytest.fixture(autouse=True)
def _clean_store():
    app_module.store.clear()
    yield
    app_module.store.clear()


@pytest.fixture()
def client():
    return TestClient(app_module.app)


def _execution(rows=(( "A", 1),)) -> SandboxResult:
    data = list(rows)
    return SandboxResult(
        ok=True,
        columns=["category", "value"],
        rows=data,
        row_count=len(data),
        elapsed_ms=1.5,
    )


def _clarify_result(
    *,
    detection: DetectionResult | None = None,
    terminated_reason: str = TERM_NO_CLARIFY,
    execution: SandboxResult | None = None,
    sql: str = "SELECT 'A' AS category, 1 AS value",
    error_code: str | None = None,
) -> ClarifyResult:
    execution = execution if execution is not None else _execution()
    turn = ClarifyTurn(
        turn=1,
        asked_slot=None,
        options=(),
        answer=None,
        sql=sql,
        execution_ok=execution.ok,
        ex=None,
        error_code=error_code,
        latency_s=0.1,
        tokens=None,
        execution=execution,
    )
    return ClarifyResult(
        question="q",
        turns=(turn,),
        final_turn=1,
        detection=detection,
        business_semantics=True,
        max_turns=2,
        terminated_reason=terminated_reason,
        state_history=(),
    )


def _patch_run(monkeypatch, result: ClarifyResult, capture: dict | None = None):
    def fake(question, *, answer_callback, sql_model=None, fast_model=None,
             business_semantics=True, customer_unique_id=None, max_turns=2,
             detection=None, on_phase=None, statement_timeout_ms=None, max_rows=None,
             **_kwargs):
        if capture is not None:
            capture["question"] = question
            capture["detection"] = detection
            capture["callback"] = answer_callback
            capture["statement_timeout_ms"] = statement_timeout_ms
            capture["max_rows"] = max_rows
        if on_phase is not None:
            for phase in (AgentPhase.GENERATING, AgentPhase.EXECUTING, AgentPhase.FINISHED):
                on_phase(phase)
        return result

    monkeypatch.setattr(app_module, "run_clarification", fake)


def _events(text: str) -> list[tuple[str, dict]]:
    parsed: list[tuple[str, dict]] = []
    for frame in text.split("\n\n"):
        frame = frame.strip()
        if not frame or frame.startswith(":"):
            continue
        event = "message"
        data = None
        for line in frame.splitlines():
            if line.startswith("event:"):
                event = line[len("event:"):].strip()
            elif line.startswith("data:"):
                data = json.loads(line[len("data:"):].strip())
        assert data is not None
        parsed.append((event, data))
    return parsed


def test_ask_streams_session_turn_result_chart_done(client, monkeypatch):
    _patch_run(monkeypatch, _clarify_result())
    response = client.post("/api/ask", json={"question": "各品类销售额"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")

    events = _events(response.text)
    names = [name for name, _ in events]
    assert names[0] == "session"
    assert {"phase", "turn", "result", "chart", "done"} <= set(names)
    assert names[-1] == "done"

    session_id = events[0][1]["session_id"]
    assert session_id
    assert all(data["session_id"] == session_id for _, data in events)
    assert events[-1][1]["needs_clarification"] is False
    assert events[-1][1]["terminated_reason"] == TERM_NO_CLARIFY

    chart = [data for name, data in events if name == "chart"][0]
    assert chart["type"] == "table"

    result = [data for name, data in events if name == "result"][0]
    assert result["columns"] == ["category", "value"]
    assert result["rows"] == [["A", 1]]

    explain = [data for name, data in events if name == "explain"][0]
    assert explain["summary"] == "查询返回 1 行：category = A，value = 1。"
    assert explain["trace"] == {"parse_ok": True, "tables": [], "unknown": []}


def test_ask_explain_includes_trace_for_executed_sql(client, monkeypatch):
    _patch_run(
        monkeypatch,
        _clarify_result(
            sql=(
                "SELECT product_category_name, count(*) AS value "
                "FROM products GROUP BY product_category_name"
            ),
        ),
    )
    response = client.post("/api/ask", json={"question": "各品类数量"})
    events = _events(response.text)

    explain = [data for name, data in events if name == "explain"][0]
    trace = explain["trace"]
    assert explain["turn"] == 1
    assert trace["parse_ok"] is True
    assert trace["unknown"] == []
    assert [(table["name"], table["columns"]) for table in trace["tables"]] == [
        ("products", ["product_category_name"])
    ]


def test_ask_explain_reports_execution_failure(client, monkeypatch):
    failure = SandboxResult(ok=False, error_code="syntax_error", error_message="bad sql")
    _patch_run(monkeypatch, _clarify_result(execution=failure, error_code="syntax_error"))
    response = client.post("/api/ask", json={"question": "坏 SQL"})
    events = _events(response.text)

    explain = [data for name, data in events if name == "explain"][0]
    assert explain["summary"] == "查询未执行成功，暂无结论。"


def test_ask_empty_question_returns_error_event(client):
    response = client.post("/api/ask", json={"question": "   "})
    events = _events(response.text)
    assert events[0][0] == "error"
    assert events[0][1]["code"] == "empty_question"


def test_answer_reuses_detection_and_applies_option(client, monkeypatch):
    detection = DetectionResult(slot="sales_amount", divergent=True, reason="divergent")
    capture: dict = {}
    _patch_run(
        monkeypatch,
        _clarify_result(detection=detection, terminated_reason=TERM_DEGRADED),
        capture,
    )

    ask = client.post("/api/ask", json={"question": "各品类销售额"})
    ask_events = _events(ask.text)
    names = [name for name, _ in ask_events]
    assert "clarification" in names
    clarification = [data for name, data in ask_events if name == "clarification"][0]
    assert clarification["slot"] == "sales_amount"
    assert clarification["default_option_id"] == "goods_only"
    assert ask_events[-1][1]["needs_clarification"] is True
    session_id = ask_events[0][1]["session_id"]

    assert capture["callback"](build_question("sales_amount")) is None

    capture.clear()
    answer = client.post(
        "/api/answer",
        json={"session_id": session_id, "slot": "sales_amount", "option_id": "with_freight"},
    )
    answer_events = _events(answer.text)
    assert answer_events[-1][0] == "done"
    assert answer_events[-1][1]["needs_clarification"] is False
    assert capture["detection"] is detection
    assert capture["callback"](build_question("sales_amount")) == "with_freight"

    session = app_module.store.get(session_id)
    assert session is not None
    assert session.pending is None


def test_answer_rejects_unknown_session(client):
    response = client.post(
        "/api/answer",
        json={"session_id": "nope", "slot": "sales_amount", "option_id": "goods_only"},
    )
    events = _events(response.text)
    assert events[0][0] == "error"
    assert events[0][1]["code"] == "session_not_found"


def test_answer_rejects_invalid_option(client, monkeypatch):
    detection = DetectionResult(slot="sales_amount", divergent=True, reason="divergent")
    _patch_run(
        monkeypatch,
        _clarify_result(detection=detection, terminated_reason=TERM_DEGRADED),
    )
    ask = client.post("/api/ask", json={"question": "各品类销售额"})
    session_id = _events(ask.text)[0][1]["session_id"]

    response = client.post(
        "/api/answer",
        json={"session_id": session_id, "slot": "sales_amount", "option_id": "unknown"},
    )
    events = _events(response.text)
    assert events[0][0] == "error"
    assert events[0][1]["code"] == "invalid_option"


def test_answer_without_pending_returns_error(client, monkeypatch):
    _patch_run(monkeypatch, _clarify_result())
    ask = client.post("/api/ask", json={"question": "总订单数"})
    session_id = _events(ask.text)[0][1]["session_id"]

    response = client.post(
        "/api/answer",
        json={"session_id": session_id, "slot": "sales_amount", "option_id": "goods_only"},
    )
    events = _events(response.text)
    assert events[0][1]["code"] == "no_pending_clarification"


def test_health_reports_session_count(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["ok"] is True


def test_root_describes_api_and_points_to_docs(client):
    response = client.get("/")
    assert response.status_code == 200
    assert response.json()["service"] == "sqlmate-api"


def test_cors_allows_vite_dev_origin(client):
    response = client.get("/api/health", headers={"Origin": "http://localhost:5173"})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_ask_passes_online_sandbox_limits(client, monkeypatch):
    capture: dict = {}
    _patch_run(monkeypatch, _clarify_result(), capture)
    client.post("/api/ask", json={"question": "各品类销售额"})
    assert capture["statement_timeout_ms"] == app_module.settings.web_sandbox_timeout_ms
    assert capture["max_rows"] == app_module.settings.web_sandbox_max_rows


def test_meta_reports_demo_snapshot(client, monkeypatch):
    from sqlmate.execution.snapshot import SnapshotInfo

    monkeypatch.setattr(
        app_module,
        "probe_snapshot",
        lambda dsn: SnapshotInfo(
            demo=True,
            snapshot_id="demo-2018",
            rules={"kind": "demo_trimmed"},
            row_counts={"orders": 54011},
        ),
    )
    body = client.get("/api/meta").json()
    assert body["demo_trimmed"] is True
    assert body["snapshot_id"] == "demo-2018"
    assert "演示裁剪" in body["note"]


def test_meta_reports_full_snapshot(client, monkeypatch):
    from sqlmate.execution.snapshot import SnapshotInfo

    monkeypatch.setattr(app_module, "probe_snapshot", lambda dsn: SnapshotInfo(demo=False))
    body = client.get("/api/meta").json()
    assert body["demo_trimmed"] is False
    assert "全量" in body["note"]


def test_meta_degrades_when_probe_fails(client, monkeypatch):
    from sqlmate.execution.snapshot import SnapshotProbeError

    def boom(dsn: str):
        raise SnapshotProbeError("db down")

    monkeypatch.setattr(app_module, "probe_snapshot", boom)
    body = client.get("/api/meta").json()
    assert body["demo_trimmed"] is None
    assert body["snapshot_id"] is None
