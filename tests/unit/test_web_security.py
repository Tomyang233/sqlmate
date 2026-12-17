"""阶段 7.0 接口与安全：请求大小、异常脱敏、CORS 白名单、限流与预算。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from sqlmate.agent.clarify.loop import ClarifyResult, ClarifyTurn, TERM_NO_CLARIFY
from sqlmate.execution.sandbox import SandboxResult
from sqlmate.web import app as app_module
from sqlmate.web.security import InMemoryRateLimitStore, budget_day_key

TESTCLIENT_IP = "testclient"


def _ok_result(tokens: dict | None = None) -> ClarifyResult:
    execution = SandboxResult(ok=True, columns=["v"], rows=[(1,)], row_count=1, elapsed_ms=1.0)
    turn = ClarifyTurn(
        turn=1, asked_slot=None, options=(), answer=None, sql="SELECT 1",
        execution_ok=True, ex=None, error_code=None, latency_s=0.1,
        tokens=tokens, execution=execution,
    )
    return ClarifyResult(
        question="各品类销售额", turns=(turn,), final_turn=1, detection=None,
        business_semantics=True, max_turns=2, terminated_reason=TERM_NO_CLARIFY,
        state_history=(),
    )


def _parse_sse(text: str) -> list[tuple[str, str]]:
    events: list[tuple[str, str]] = []
    event_type = "message"
    for line in text.splitlines():
        if line.startswith("event:"):
            event_type = line[len("event:"):].strip()
        elif line.startswith("data:"):
            events.append((event_type, line[len("data:"):].strip()))
    return events


@pytest.fixture(autouse=True)
def _clean_store():
    app_module.store.clear()
    yield
    app_module.store.clear()


@pytest.fixture(autouse=True)
def _isolated_rate_store(monkeypatch):
    """每个测试用独立内存计数，避免测试间 / 与默认 store 串扰。"""
    store = InMemoryRateLimitStore()
    monkeypatch.setattr(app_module, "rate_limit_store", store)
    return store


@pytest.fixture()
def client():
    # raise_server_exceptions=False：验证异常被处理器转为 500 响应，而非在测试里重抛。
    return TestClient(app_module.app, raise_server_exceptions=False)


def test_oversized_request_returns_413_without_stack(client):
    big = {"question": "x" * (app_module.settings.web_request_max_bytes + 100)}
    response = client.post("/api/ask", json=big)
    assert response.status_code == 413
    body = response.json()
    assert body["error"]["code"] == "payload_too_large"
    # 不回传内部堆栈或敏感配置
    assert "Traceback" not in response.text
    assert "sqlmate" not in response.text


def test_unhandled_exception_returns_generic_500(client, monkeypatch):
    monkeypatch.setattr(app_module.logger, "exception", lambda *_a, **_k: None)

    def boom(*_args, **_kwargs):
        raise RuntimeError("secret-sql-leak should never reach client")

    monkeypatch.setattr(app_module, "build_evidence", boom)
    response = client.get("/api/evidence")
    assert response.status_code == 500
    body = response.json()
    assert body["error"]["code"] == "internal_error"
    assert "secret-sql-leak" not in response.text
    assert "Traceback" not in response.text
    assert "RuntimeError" not in response.text


def test_cors_allows_whitelisted_origin(client):
    response = client.get("/api/health", headers={"Origin": "http://localhost:5173"})
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_cors_rejects_non_whitelisted_origin(client):
    response = client.get("/api/health", headers={"Origin": "https://evil.example.com"})
    assert "access-control-allow-origin" not in response.headers


def test_cors_preflight_lists_only_allowed_methods(client):
    response = client.options(
        "/api/ask",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert response.status_code == 200
    allow = response.headers.get("access-control-allow-methods", "")
    assert "POST" in allow
    assert "DELETE" not in allow
    assert "PUT" not in allow


def test_rate_limit_returns_429_and_stops_model_calls(client, monkeypatch):
    monkeypatch.setattr(app_module.settings, "web_rate_limit_per_minute", 2)
    calls = {"n": 0}

    def fake(*_a, **_k):
        calls["n"] += 1
        return _ok_result()

    monkeypatch.setattr(app_module, "run_clarification", fake)
    payload = {"question": "各品类销售额", "session_id": "rl-sess"}
    assert client.post("/api/ask", json=payload).status_code == 200
    assert client.post("/api/ask", json=payload).status_code == 200
    blocked = client.post("/api/ask", json=payload)
    assert blocked.status_code == 429
    detail = blocked.json()["detail"]
    assert detail["code"] == "rate_limited"
    assert detail["retry_after_s"] is not None
    # 超限后不再调用模型，不静默重试
    assert calls["n"] == 2


def test_budget_exhausted_returns_sse_event_without_model(client, monkeypatch, _isolated_rate_store):
    monkeypatch.setattr(app_module.settings, "web_daily_token_budget", 100)
    _isolated_rate_store.consume_budget(budget_day_key(TESTCLIENT_IP), 100, ttl_s=99999)
    called = {"n": 0}

    def fake(*_a, **_k):
        called["n"] += 1
        return _ok_result()

    monkeypatch.setattr(app_module, "run_clarification", fake)
    response = client.post("/api/ask", json={"question": "各品类销售额"})
    assert response.status_code == 200  # SSE 连接建立，但只发预算耗尽事件
    events = _parse_sse(response.text)
    error_payloads = [data for et, data in events if et == "error"]
    assert any("budget_exhausted" in payload for payload in error_payloads)
    assert called["n"] == 0


def test_successful_ask_consumes_tokens_into_budget(client, monkeypatch, _isolated_rate_store):
    monkeypatch.setattr(app_module.settings, "web_daily_token_budget", 1000)
    monkeypatch.setattr(
        app_module, "run_clarification",
        lambda *_a, **_k: _ok_result(tokens={"total_tokens": 250}),
    )
    client.post("/api/ask", json={"question": "各品类销售额"})
    used = _isolated_rate_store.check_budget(budget_day_key(TESTCLIENT_IP), 1000).used
    assert used == 250


def test_evidence_is_rate_limited_but_not_budget_gated(client, monkeypatch, _isolated_rate_store):
    monkeypatch.setattr(app_module.settings, "web_daily_token_budget", 1)
    _isolated_rate_store.consume_budget(budget_day_key(TESTCLIENT_IP), 999, ttl_s=99999)
    monkeypatch.setattr(app_module, "build_evidence", lambda *_a, **_k: {"ok": True})
    response = client.get("/api/evidence")
    # 预算耗尽不应拦截只读证据页
    assert response.status_code == 200
    assert response.json() == {"ok": True}
