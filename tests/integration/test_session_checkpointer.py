"""会话 checkpointer 集成测试（阶段 7.3）：真实 PG 上的恢复、过期清理与账号边界。

需要 ``SESSION_DSN``（``olist_session`` 账号，带 ``options=-csearch_path=session_state``），
且已应用 ``db/init/07_session_state.sql``；未配置时跳过。
模型与沙箱执行都用假实现，不产生模型费用、不碰业务数据。
"""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest
from langgraph.types import Command

from sqlmate.agent.clarify import loop as loop_module
from sqlmate.agent.clarify.detect import DetectionResult
from sqlmate.agent.clarify.loop import TERM_CLARIFIED
from sqlmate.agent.generate import Generation
from sqlmate.execution.sandbox import SandboxResult
from sqlmate.orchestration.checkpointer import (
    prune_expired_sessions,
    probe_session_store,
    session_checkpointer,
)
from sqlmate.orchestration.graph import build_graph
from sqlmate.orchestration.state import decode_result

DSN = os.getenv("SESSION_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="SESSION_DSN 未配置")


@pytest.fixture(autouse=True)
def _fake_kernel(monkeypatch):
    monkeypatch.setattr(
        loop_module,
        "detect_ambiguity",
        lambda *args, **kw: DetectionResult(slot="sales_amount", divergent=True),
    )

    def fake_generate(question, model=None, customer_unique_id=None, *,
                      business_semantics=False, clarification=None):
        sql = "SELECT 100" if clarification else "SELECT 1"
        return Generation(sql=sql, raw=sql, latency_s=0.01)

    monkeypatch.setattr(loop_module, "generate_sql", fake_generate)
    monkeypatch.setattr(
        loop_module,
        "execute_sql",
        lambda sql: SandboxResult(ok=True, columns=["n"], rows=[(1,)], row_count=1),
    )


def test_resume_across_connections_and_prune_expired():
    assert DSN is not None
    thread_id = f"it-{uuid.uuid4().hex}"
    config = {"configurable": {"thread_id": thread_id}}

    # 第一个连接（进程 A）：问 → 中断，状态落 PG
    with session_checkpointer(DSN) as saver:
        out = build_graph(saver).invoke({"question": "销售总额是多少？"}, config)
    assert out["__interrupt__"][0].value["slot"] == "sales_amount"

    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM session_state.checkpoints WHERE thread_id = %s",
            (thread_id,),
        )
        row = cur.fetchone()
    assert row is not None and row[0] > 0

    # 第二个连接（进程 B / 重启后）：从持久化中断点恢复
    with session_checkpointer(DSN) as saver:
        resumed = build_graph(saver).invoke(Command(resume="with_freight"), config)
    result = decode_result(resumed["result"])
    assert result.terminated_reason == TERM_CLARIFIED
    assert result.final_turn == 2

    probe_session_store(DSN)
    assert prune_expired_sessions(DSN, ttl_s=24 * 3600) == 0  # 未过期不清理
    assert prune_expired_sessions(DSN, ttl_s=0) >= 1  # ttl=0 全部过期

    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
            cur.execute(
                f"SELECT count(*) FROM session_state.{table} WHERE thread_id = %s",
                (thread_id,),
            )
            row = cur.fetchone()
            assert row is not None and row[0] == 0, table


def test_session_role_cannot_touch_business_or_rate_tables():
    assert DSN is not None
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("SELECT count(*) FROM public.orders")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("INSERT INTO public.rate_counters (key) VALUES ('x')")
