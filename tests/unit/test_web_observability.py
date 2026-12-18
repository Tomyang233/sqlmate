"""阶段 7.2：存活 / 就绪检查与只读看板接口。"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from sqlmate.settings import Settings
from sqlmate.web import app as app_module
from sqlmate.web import health as health_module
from sqlmate.web.security import InMemoryRateLimitStore

READY_OK: dict[str, Any] = {
    "status": "ok",
    "ok": True,
    "components": {
        "database": {"ok": True, "latency_ms": 1, "error_code": None},
        "state_store": {"ok": True, "latency_ms": 1, "error_code": None},
        "artifacts": {"ok": True, "latency_ms": 0, "error_code": None},
    },
}
READY_FAIL: dict[str, Any] = {
    "status": "fail",
    "ok": False,
    "components": {
        "database": {"ok": False, "latency_ms": 1, "error_code": "db_unavailable"},
        "state_store": {"ok": True, "latency_ms": 1, "error_code": None},
        "artifacts": {"ok": True, "latency_ms": 0, "error_code": None},
    },
}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.setattr(app_module, "rate_limit_store", InMemoryRateLimitStore())
    app_module.store.clear()
    yield
    app_module.store.clear()


@pytest.fixture()
def client():
    return TestClient(app_module.app)


def test_live_probe_does_not_touch_dependencies(client, monkeypatch):
    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("live 探针不应访问任何依赖")

    monkeypatch.setattr(app_module, "probe_readiness", boom)
    response = client.get("/api/health/live")
    assert response.status_code == 200
    assert response.json() == {"ok": True, "status": "live"}


def test_ready_returns_200_when_dependencies_ok(client, monkeypatch):
    monkeypatch.setattr(app_module, "probe_readiness", lambda *_a: (True, READY_OK))
    response = client.get("/api/health/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_ready_returns_503_when_database_unavailable(client, monkeypatch):
    monkeypatch.setattr(app_module, "probe_readiness", lambda *_a: (False, READY_FAIL))
    response = client.get("/api/health/ready")
    assert response.status_code == 503
    assert response.json()["components"]["database"]["error_code"] == "db_unavailable"


def test_probe_business_db_reports_unavailable(monkeypatch):
    def boom(_dsn: str) -> Any:
        raise RuntimeError("db down")

    monkeypatch.setattr(health_module, "get_pool", boom)
    health = health_module.probe_business_db(Settings(sqlmate_dsn="postgresql://x"))
    assert health.ok is False
    assert health.error_code == "db_unavailable"


def test_probe_state_store_reports_unavailable():
    class _BrokenStore(InMemoryRateLimitStore):
        def check_budget(self, day_key: str, limit: int):  # noqa: ANN201
            raise RuntimeError("state down")

    health = health_module.probe_state_store(
        Settings(), _BrokenStore()
    )
    assert health.ok is False
    assert health.error_code == "state_store_unavailable"


def test_metrics_requires_token_when_configured(client, monkeypatch):
    monkeypatch.setattr(app_module.settings, "web_metrics_token", "tok-123")
    monkeypatch.setattr(
        app_module.settings, "web_state_dsn", "postgresql://state"
    )
    unauthorized = client.get("/api/metrics/summary")
    assert unauthorized.status_code == 401
    assert unauthorized.json()["detail"]["code"] == "metrics_unauthorized"

    monkeypatch.setattr(
        app_module, "build_metrics_summary", lambda *_a, **_k: {"requests": {"total": 1}}
    )
    authorized = client.get(
        "/api/metrics/summary", headers={"X-Metrics-Token": "tok-123"}
    )
    assert authorized.status_code == 200
    assert authorized.json()["requests"]["total"] == 1


def test_metrics_returns_503_without_state_dsn(client, monkeypatch):
    monkeypatch.setattr(app_module.settings, "web_metrics_token", None)
    monkeypatch.setattr(app_module.settings, "web_state_dsn", None)
    response = client.get("/api/metrics/summary")
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "metrics_unavailable"


def test_metrics_maps_invalid_window_to_400(client, monkeypatch):
    from sqlmate.observability.summary import MetricsUnavailableError

    monkeypatch.setattr(app_module.settings, "web_metrics_token", None)
    monkeypatch.setattr(
        app_module.settings, "web_state_dsn", "postgresql://state"
    )

    def invalid(*_args: Any, **_kwargs: Any) -> Any:
        raise ValueError("days 必须 >= 1")

    monkeypatch.setattr(app_module, "build_metrics_summary", invalid)
    response = client.get("/api/metrics/summary?days=0")
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "invalid_window"

    def unavailable(*_args: Any, **_kwargs: Any) -> Any:
        raise MetricsUnavailableError("指标表不可用")

    monkeypatch.setattr(app_module, "build_metrics_summary", unavailable)
    response = client.get("/api/metrics/summary")
    assert response.status_code == 503


def test_record_result_metrics_fills_context(monkeypatch):
    """端到端确认澄清轮次、错误码与 token 进入请求上下文（指标落盘依据）。"""
    from sqlmate.agent.clarify.detect import DetectionResult
    from sqlmate.agent.clarify.loop import ClarifyResult, ClarifyTurn, TERM_CLARIFIED
    from sqlmate.execution.sandbox import SandboxResult
    from sqlmate.observability import RequestContext, current_context
    from sqlmate.observability.context import bind_context, reset_context

    execution = SandboxResult(
        ok=True, columns=["v"], rows=[(1,)], row_count=1, elapsed_ms=1.0
    )
    first = ClarifyTurn(
        turn=1,
        asked_slot=None,
        options=(),
        answer=None,
        sql="SELECT 1",
        execution_ok=True,
        ex=None,
        error_code=None,
        latency_s=0.1,
        tokens={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        execution=execution,
    )
    second = ClarifyTurn(
        turn=2,
        asked_slot="sales_amount",
        options=(),
        answer="goods_only",
        sql="SELECT 2",
        execution_ok=True,
        ex=None,
        error_code="llm_error",
        latency_s=0.1,
        tokens={"input_tokens": 4, "output_tokens": 1, "total_tokens": 5},
        execution=execution,
    )
    detection = DetectionResult(
        slot="sales_amount",
        divergent=True,
        tokens={"input_tokens": 3, "output_tokens": 2, "total_tokens": 5},
    )
    result = ClarifyResult(
        question="q",
        turns=(first, second),
        final_turn=2,
        detection=detection,
        business_semantics=True,
        max_turns=2,
        terminated_reason=TERM_CLARIFIED,
        state_history=(),
    )

    token = bind_context(RequestContext(request_id="r-1"))
    try:
        app_module._record_result_metrics(result, count_detection=False)
        context = current_context()
    finally:
        reset_context(token)

    assert context is not None
    assert context.clarify_turns == 2
    assert context.error_code == "llm_error"
    assert [usage.role for usage in context.usages] == ["sql", "sql"]
    assert [usage.total_tokens for usage in context.usages] == [15, 5]


def test_record_result_metrics_counts_detection_only_on_first_turn():
    """首轮检测成本只记一次；/api/answer 复用检测结论时不重复计数。"""
    from sqlmate.agent.clarify.detect import DetectionResult
    from sqlmate.agent.clarify.loop import ClarifyResult, ClarifyTurn, TERM_DEGRADED
    from sqlmate.execution.sandbox import SandboxResult
    from sqlmate.observability import RequestContext, current_context
    from sqlmate.observability.context import bind_context, reset_context

    execution = SandboxResult(
        ok=True, columns=["v"], rows=[(1,)], row_count=1, elapsed_ms=1.0
    )
    turn = ClarifyTurn(
        turn=1,
        asked_slot=None,
        options=(),
        answer=None,
        sql="SELECT 1",
        execution_ok=True,
        ex=None,
        error_code=None,
        latency_s=0.1,
        tokens={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        execution=execution,
    )
    detection = DetectionResult(
        slot="sales_amount",
        divergent=True,
        tokens={"input_tokens": 3, "output_tokens": 2, "total_tokens": 5},
    )
    result = ClarifyResult(
        question="q",
        turns=(turn,),
        final_turn=1,
        detection=detection,
        business_semantics=True,
        max_turns=2,
        terminated_reason=TERM_DEGRADED,
        state_history=(),
    )

    token = bind_context(RequestContext(request_id="r-1"))
    try:
        app_module._record_result_metrics(result, count_detection=False)
        context = current_context()
    finally:
        reset_context(token)

    assert context is not None
    assert [usage.role for usage in context.usages] == ["sql"]


def test_record_result_metrics_counts_detection_when_requested():
    """首问请求（内存实现首问 / 图实现非中断首问）才统计检测成本。"""
    from sqlmate.agent.clarify.detect import DetectionResult
    from sqlmate.agent.clarify.loop import ClarifyResult, ClarifyTurn, TERM_NO_CLARIFY
    from sqlmate.execution.sandbox import SandboxResult
    from sqlmate.observability import RequestContext, current_context
    from sqlmate.observability.context import bind_context, reset_context

    execution = SandboxResult(
        ok=True, columns=["v"], rows=[(1,)], row_count=1, elapsed_ms=1.0
    )
    turn = ClarifyTurn(
        turn=1,
        asked_slot=None,
        options=(),
        answer=None,
        sql="SELECT 1",
        execution_ok=True,
        ex=None,
        error_code=None,
        latency_s=0.1,
        tokens={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        execution=execution,
    )
    detection = DetectionResult(
        slot="sales_amount",
        divergent=False,
        tokens={"input_tokens": 3, "output_tokens": 2, "total_tokens": 5},
    )
    result = ClarifyResult(
        question="q",
        turns=(turn,),
        final_turn=1,
        detection=detection,
        business_semantics=True,
        max_turns=2,
        terminated_reason=TERM_NO_CLARIFY,
        state_history=(),
    )

    token = bind_context(RequestContext(request_id="r-1"))
    try:
        app_module._record_result_metrics(result, count_detection=True)
        context = current_context()
    finally:
        reset_context(token)

    assert context is not None
    assert [usage.role for usage in context.usages] == ["sql", "fast"]
