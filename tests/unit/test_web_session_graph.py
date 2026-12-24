"""阶段 7.3 在线图入口：中断 / 恢复、结构化错误与不重复首轮调用。

每个请求都会重新 ``build_graph`` + 新建 checkpointer 上下文，共享同一个 saver
等价于「服务重启 / 另一个 worker 用同一会话库」，因此这些用例也覆盖跨进程恢复。
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from sqlmate.agent.clarify import loop as loop_module
from sqlmate.agent.clarify.detect import DetectionResult
from sqlmate.agent.generate import Generation
from sqlmate.execution.sandbox import SandboxResult
from sqlmate.web import app as app_module
from sqlmate.web.sessions import session_graph as graph_module


class _Kernel:
    """统计检测与生成次数，验证恢复不重跑首轮。"""

    def __init__(self) -> None:
        self.detections = 0
        self.generations: list[str | None] = []

    def detect(self, *args: Any, **kwargs: Any) -> DetectionResult:
        self.detections += 1
        return DetectionResult(slot="sales_amount", divergent=True)

    def generate(self, question, model=None, customer_unique_id=None, *,
                 business_semantics=False, clarification=None) -> Generation:
        self.generations.append(clarification)
        sql = "SELECT 100" if (clarification and "freight_value" in clarification) else "SELECT 1"
        return Generation(
            sql=sql,
            raw=sql,
            latency_s=0.01,
            tokens={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        )


def _execute(sql: str, **_kwargs: Any) -> SandboxResult:
    value = 100 if "100" in sql else 1
    return SandboxResult(ok=True, columns=["n"], rows=[(value,)], row_count=1)


@pytest.fixture()
def kernel(monkeypatch) -> _Kernel:
    kernel = _Kernel()
    monkeypatch.setattr(loop_module, "detect_ambiguity", kernel.detect)
    monkeypatch.setattr(loop_module, "generate_sql", kernel.generate)
    monkeypatch.setattr(loop_module, "execute_sql", _execute)
    return kernel


@pytest.fixture()
def client(monkeypatch):
    """打开图入口：共享 checkpointer，会话过期清理不打真实数据库。"""
    saver = InMemorySaver()

    @contextmanager
    def fake_checkpointer(_dsn: str):
        yield saver

    monkeypatch.setattr(graph_module, "session_checkpointer", fake_checkpointer)
    monkeypatch.setattr(app_module, "prune_sessions_if_due", lambda *_a, **_kw: 0)
    monkeypatch.setattr(app_module.settings, "session_dsn", "postgresql://fake/olist")
    with TestClient(app_module.app) as test_client:
        yield test_client


def _events(text: str) -> list[tuple[str, dict[str, Any]]]:
    parsed: list[tuple[str, dict[str, Any]]] = []
    for frame in text.split("\n\n"):
        frame = frame.strip()
        if not frame or frame.startswith(":"):
            continue
        event = "message"
        data: dict[str, Any] | None = None
        for line in frame.splitlines():
            if line.startswith("event:"):
                event = line[len("event:"):].strip()
            elif line.startswith("data:"):
                data = json.loads(line[len("data:"):].strip())
        assert data is not None
        parsed.append((event, data))
    return parsed


def test_ask_interrupts_then_answer_resumes_without_rerun(client, kernel):
    ask = client.post("/api/ask", json={"question": "各品类销售额"})
    ask_events = _events(ask.text)
    names = [name for name, _ in ask_events]
    assert names[0] == "session"
    assert "phase" in names  # 图节点通过 progress 钩子转发状态转移
    assert names[-1] == "done"

    clarification = [data for name, data in ask_events if name == "clarification"][0]
    assert clarification["slot"] == "sales_amount"
    assert clarification["default_option_id"] == "goods_only"
    assert ask_events[-1][1]["needs_clarification"] is True
    session_id = ask_events[0][1]["session_id"]
    assert all(data["session_id"] == session_id for _, data in ask_events)

    assert kernel.detections == 1
    assert len(kernel.generations) == 1  # 首问只跑一次基线生成

    answer = client.post(
        "/api/answer",
        json={"session_id": session_id, "slot": "sales_amount", "option_id": "with_freight"},
    )
    answer_events = _events(answer.text)
    names = [name for name, _ in answer_events]
    assert {"turn", "result", "explain", "chart", "done"} <= set(names)
    assert answer_events[-1][1]["needs_clarification"] is False

    result = [data for name, data in answer_events if name == "turn"][0]["result"]
    assert result["final_turn"] == 2
    assert result["turns"][1]["answer"] == "with_freight"
    assert [row for row in [data for name, data in answer_events if name == "result"][0]["rows"]] == [[100]]

    assert kernel.detections == 1  # 恢复不重跑检测
    assert len(kernel.generations) == 2  # 只追加第二轮生成


def test_answer_unknown_session_returns_structured_error(client):
    response = client.post(
        "/api/answer",
        json={"session_id": "nope", "slot": "sales_amount", "option_id": "goods_only"},
    )
    events = _events(response.text)
    assert [name for name, _ in events] == ["session", "error"]
    assert events[-1][1]["code"] == "session_not_found"


def test_answer_rejects_slot_mismatch(client, kernel):
    ask_events = _events(
        client.post("/api/ask", json={"question": "各品类销售额"}).text
    )
    session_id = ask_events[0][1]["session_id"]

    response = client.post(
        "/api/answer",
        json={"session_id": session_id, "slot": "time_range", "option_id": "rolling_30d"},
    )
    events = _events(response.text)
    assert events[-1][0] == "error"
    assert events[-1][1]["code"] == "slot_mismatch"
    assert kernel.detections == 1


def test_answer_rejects_invalid_option(client, kernel):
    ask_events = _events(
        client.post("/api/ask", json={"question": "各品类销售额"}).text
    )
    session_id = ask_events[0][1]["session_id"]

    response = client.post(
        "/api/answer",
        json={"session_id": session_id, "slot": "sales_amount", "option_id": "not_in_protocol"},
    )
    events = _events(response.text)
    assert events[-1][0] == "error"
    assert events[-1][1]["code"] == "invalid_option"
    assert len(kernel.generations) == 1  # 非法选项不触发第二轮生成


def test_answer_after_finished_session_reports_no_pending(client, kernel):
    ask_events = _events(
        client.post("/api/ask", json={"question": "各品类销售额"}).text
    )
    session_id = ask_events[0][1]["session_id"]
    client.post(
        "/api/answer",
        json={"session_id": session_id, "slot": "sales_amount", "option_id": "goods_only"},
    )

    repeat = client.post(
        "/api/answer",
        json={"session_id": session_id, "slot": "sales_amount", "option_id": "goods_only"},
    )
    events = _events(repeat.text)
    assert events[-1][0] == "error"
    assert events[-1][1]["code"] == "no_pending_clarification"
    assert len(kernel.generations) == 2  # 已完成会话不再生成


def test_ask_again_discards_previous_interrupt(client, kernel):
    first = _events(client.post("/api/ask", json={"question": "各品类销售额"}).text)
    session_id = first[0][1]["session_id"]

    second = _events(
        client.post(
            "/api/ask", json={"question": "各品类销售额", "session_id": session_id}
        ).text
    )
    assert second[0][1]["session_id"] == session_id
    assert [name for name, _ in second][-1] == "done"
    assert second[-1][1]["needs_clarification"] is True

    answer = _events(
        client.post(
            "/api/answer",
            json={"session_id": session_id, "slot": "sales_amount", "option_id": "goods_only"},
        ).text
    )
    result = [data for name, data in answer if name == "turn"][0]["result"]
    assert result["turns"][1]["answer"] == "goods_only"


def test_health_reports_graph_backend(client):
    body = client.get("/api/health").json()
    assert body["ok"] is True
    assert body["session_backend"] == "graph"
    assert body["sessions"] is None


def test_meta_reports_persistent_sessions(client, monkeypatch):
    from sqlmate.execution.snapshot import SnapshotInfo

    monkeypatch.setattr(app_module, "probe_snapshot", lambda dsn: SnapshotInfo(demo=False))
    body = client.get("/api/meta").json()
    assert body["session_persistent"] is True


def test_expired_uses_latest_checkpoint_time():
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    fresh = (now - timedelta(seconds=30)).isoformat()
    stale = (now - timedelta(hours=3)).isoformat()
    assert graph_module._expired(fresh, 7200) is False
    assert graph_module._expired(stale, 7200) is True
    assert graph_module._expired(None, 7200) is False
    assert graph_module._expired("not-a-time", 7200) is False


def test_prune_is_throttled_and_swallows_failures(monkeypatch):
    calls: list[int] = []

    def fake_prune(_dsn: str, ttl_s: int) -> int:
        calls.append(ttl_s)
        return 2

    monkeypatch.setattr(graph_module, "_last_prune_at", 0.0)
    monkeypatch.setattr(graph_module, "prune_expired_sessions", fake_prune)
    settings = app_module.settings
    monkeypatch.setattr(settings, "session_dsn", "postgresql://fake/olist")

    assert graph_module.prune_sessions_if_due(settings, now=1000.0) == 2
    assert graph_module.prune_sessions_if_due(settings, now=1001.0) == 0  # 节流
    assert calls == [settings.session_ttl_s]
    assert (
        graph_module.prune_sessions_if_due(
            settings, now=1000.0 + graph_module.PRUNE_MIN_INTERVAL_S + 1
        )
        == 2
    )

    def boom(_dsn: str, _ttl_s: int) -> int:
        raise RuntimeError("db down")

    monkeypatch.setattr(graph_module, "prune_expired_sessions", boom)
    assert graph_module.prune_sessions_if_due(settings, now=1e6) == 0
