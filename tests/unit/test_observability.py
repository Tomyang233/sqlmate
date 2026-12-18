"""阶段 7.2 可观测性：request_id、结构化日志脱敏、指标上下文与中间件。"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from sqlmate.observability import (
    LlmUsage,
    NullMetricsRecorder,
    ObservabilityMiddleware,
    RequestContext,
    build_metrics_recorder,
    current_request_id,
    new_request_id,
    normalize_request_id,
    note_budget_blocked,
    note_clarify_turns,
    record_llm_usage,
    scrub,
    scrub_event,
    set_session_id,
)
from sqlmate.observability.context import bind_context, reset_context
from sqlmate.observability.logging import ContextFilter, JsonFormatter
from sqlmate.observability.metrics import PostgresMetricsRecorder
from sqlmate.settings import Settings

HEX_ID = re.compile(r"^[0-9a-f]{32}$")


class _FakeRecorder:
    def __init__(self) -> None:
        self.calls: list[tuple[RequestContext, int, int]] = []

    async def record(
        self, context: RequestContext, *, status: int, latency_ms: int
    ) -> None:
        self.calls.append((context, status, latency_ms))


def _build_app(recorder: _FakeRecorder) -> FastAPI:
    app = FastAPI()

    @app.get("/ping")
    def ping() -> dict[str, bool]:
        assert current_request_id()
        set_session_id("sess-1")
        note_budget_blocked()
        note_clarify_turns(2)
        record_llm_usage(
            role="sql",
            model="fake-model",
            tokens={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        )
        return {"ok": True}

    app.add_middleware(ObservabilityMiddleware, recorder=recorder)
    return app


def test_request_id_generated_and_echoed_in_header() -> None:
    recorder = _FakeRecorder()
    response = TestClient(_build_app(recorder)).get("/ping")
    assert response.status_code == 200
    request_id = response.headers["x-request-id"]
    assert HEX_ID.match(request_id)
    assert recorder.calls[0][0].request_id == request_id


def test_valid_client_request_id_is_reused() -> None:
    recorder = _FakeRecorder()
    response = TestClient(_build_app(recorder)).get(
        "/ping", headers={"X-Request-ID": "client-trace-1234"}
    )
    assert response.headers["x-request-id"] == "client-trace-1234"
    assert recorder.calls[0][0].request_id == "client-trace-1234"


def test_invalid_client_request_id_is_replaced() -> None:
    recorder = _FakeRecorder()
    response = TestClient(_build_app(recorder)).get(
        "/ping", headers={"X-Request-ID": "bad id with spaces"}
    )
    assert response.headers["x-request-id"] != "bad id with spaces"
    assert HEX_ID.match(response.headers["x-request-id"])


def test_middleware_records_session_turns_budget_and_usage() -> None:
    recorder = _FakeRecorder()
    TestClient(_build_app(recorder)).get("/ping")

    context, status, latency_ms = recorder.calls[0]
    assert status == 200
    assert latency_ms >= 0
    assert context.route == "/ping"
    assert context.method == "GET"
    assert context.session_id == "sess-1"
    assert context.budget_blocked is True
    assert context.clarify_turns == 2
    assert len(context.usages) == 1
    usage = context.usages[0]
    assert (usage.role, usage.model) == ("sql", "fake-model")
    assert usage.total_tokens == 15


def test_context_is_isolated_between_requests() -> None:
    recorder = _FakeRecorder()
    client = TestClient(_build_app(recorder))
    client.get("/ping")
    client.get("/ping")
    first, second = recorder.calls[0][0], recorder.calls[1][0]
    assert first.request_id != second.request_id
    assert first is not second


def test_normalize_request_id_accepts_and_rejects() -> None:
    assert normalize_request_id("abc-DEF_123") == "abc-DEF_123"
    assert normalize_request_id(" short") is None
    assert normalize_request_id("bad id") is None
    assert normalize_request_id("") is None
    assert normalize_request_id("x" * 65) is None
    assert new_request_id() != new_request_id()


def test_scrub_removes_secrets_and_dsn_password() -> None:
    text = (
        "LLM_API_KEY=sk-secret-123 password: hunter2 "
        "dsn=postgresql://olist_ro:supersecret@localhost:5432/olist "
        "Authorization: Bearer abcdefgh12345678"
    )
    cleaned = scrub(text)
    for secret in ("sk-secret-123", "hunter2", "supersecret", "abcdefgh12345678"):
        assert secret not in cleaned
    assert "postgresql://olist_ro:***@localhost" in cleaned


def test_json_log_injects_request_context_and_scrubs() -> None:
    token = bind_context(
        RequestContext(request_id="req-abcdefgh", route="/api/ask", session_id="s-1")
    )
    try:
        record = logging.LogRecord(
            "sqlmate.web",
            logging.INFO,
            __file__,
            1,
            "llm_api_key=sk-leak start",
            None,
            None,
        )
        ContextFilter().filter(record)
        payload = json.loads(JsonFormatter().format(record))
    finally:
        reset_context(token)

    assert payload["level"] == "INFO"
    assert payload["request_id"] == "req-abcdefgh"
    assert payload["session_id"] == "s-1"
    assert payload["route"] == "/api/ask"
    assert "sk-leak" not in payload["message"]


def test_json_log_without_context_uses_placeholder() -> None:
    record = logging.LogRecord("sqlmate.web", logging.WARNING, __file__, 1, "hi", None, None)
    ContextFilter().filter(record)
    payload = json.loads(JsonFormatter().format(record))
    assert payload["request_id"] == "-"
    assert payload["session_id"] == "-"


def test_scrub_event_drops_request_payload_and_pii() -> None:
    event: dict[str, Any] = {
        "message": "boom api_key=secret-value",
        "request": {
            "url": "https://api.example.com/api/ask?token=abc",
            "data": {"question": "各品类销售额"},
            "headers": {"authorization": "Bearer xyz"},
            "cookies": {"session": "abc"},
            "query_string": "token=abc",
        },
        "user": {"id": "u-1", "email": "a@b.com", "ip_address": "1.2.3.4"},
        "exception": {"values": [{"value": "password=leak"}]},
        "breadcrumbs": {"values": [{"message": "question text"}]},
    }
    cleaned = scrub_event(event)
    request = cleaned["request"]
    assert request["url"] == "https://api.example.com/api/ask"
    for key in ("data", "headers", "cookies", "query_string"):
        assert key not in request
    assert cleaned["user"] == {"id": "u-1"}
    assert "breadcrumbs" not in cleaned
    assert "secret-value" not in cleaned["message"]
    assert "leak" not in cleaned["exception"]["values"][0]["value"]


def test_recorder_falls_back_to_null_without_state_dsn() -> None:
    recorder = build_metrics_recorder(Settings(web_state_dsn=None))
    assert isinstance(recorder, NullMetricsRecorder)


class _FakeCursor:
    def __init__(self, log: list[tuple[str, tuple[Any, ...]]]) -> None:
        self._log = log

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    def execute(self, sql: str, params: tuple[Any, ...]) -> None:
        self._log.append((" ".join(sql.split()), params))


class _FakeConnection:
    def __init__(self, log: list[tuple[str, tuple[Any, ...]]]) -> None:
        self._log = log

    def __enter__(self) -> "_FakeConnection":
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self._log)


class _FakePool:
    def __init__(self) -> None:
        self.log: list[tuple[str, tuple[Any, ...]]] = []

    def connection(self) -> _FakeConnection:
        return _FakeConnection(self.log)


def test_postgres_recorder_writes_request_and_usage_rows(monkeypatch) -> None:
    from sqlmate.observability import metrics as metrics_module

    pool = _FakePool()
    monkeypatch.setattr(metrics_module, "get_pool", lambda _dsn: pool)
    settings = Settings(
        llm_price_input_per_1m=2.0,
        llm_price_output_per_1m=8.0,
        sqlmate_env="test",
        sqlmate_release="rev-1",
    )
    recorder = PostgresMetricsRecorder("postgresql://state", settings)
    context = RequestContext(request_id="r-1", route="/api/ask", method="POST")
    context.session_id = "s-1"
    context.clarify_turns = 2
    context.error_code = "llm_error"
    context.usages.append(
        LlmUsage(
            role="sql",
            model="fake-model",
            input_tokens=1000,
            output_tokens=500,
            total_tokens=1500,
        )
    )

    recorder._insert(context, status=200, latency_ms=42)

    assert len(pool.log) == 2
    request_sql, request_params = pool.log[0]
    assert request_sql.startswith("INSERT INTO web_request_metrics")
    assert request_params[:2] == ("r-1", "s-1")
    assert request_params[4] == 200
    assert request_params[5] == 42
    assert request_params[8] == "llm_error"
    assert request_params[-2:] == ("test", "rev-1")

    usage_sql, usage_params = pool.log[1]
    assert usage_sql.startswith("INSERT INTO web_llm_usage")
    assert usage_params[2:6] == ("sql", "fake-model", 1000, 500)
    # 1000/1e6*2 + 500/1e6*8 = 0.006
    assert usage_params[7] == 0.006
