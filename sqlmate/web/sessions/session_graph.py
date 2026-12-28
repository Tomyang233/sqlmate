"""阶段 7.3：在线入口的图实现（``SESSION_DSN`` 配置时启用）。

``/api/ask`` 在 ``clarify`` 节点的 ``interrupt`` 处挂起，``/api/answer`` 以
``Command(resume=option_id)`` 恢复；检测与首轮生成的结论来自 PG checkpointer，
恢复时不重跑、不重复计费。未配置 ``SESSION_DSN`` 时在线入口仍走
``SessionStore`` 内存实现，两条路径共享同一套 SSE 契约，
便于做双实现 A/B。

本模块只服务在线会话；评测 ``runner`` 不经过这里（见 ``tests/unit/test_orchestration_boundaries.py``）。
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.types import Command

from sqlmate.agent.planning.loop import PlanningLimits
from sqlmate.agent.clarify.loop import ClarifyResult, FirstTurn
from sqlmate.agent.clarify.protocol import ClarificationQuestion
from sqlmate.agent.knowledge_context import KnowledgeLookup
from sqlmate.orchestration.checkpointer import (
    prune_expired_sessions,
    session_checkpointer,
)
from sqlmate.orchestration.graph import PhaseHook, build_graph, phase_listener
from sqlmate.orchestration.state import decode_first, decode_question, decode_result
from sqlmate.settings import Settings

from ..contract import (
    ERR_INVALID_OPTION,
    ERR_NO_PENDING_CLARIFICATION,
    ERR_SESSION_GRAPH,
    ERR_SESSION_NOT_FOUND,
    ERR_SLOT_MISMATCH,
)
from ..demo.demo_session_store import PostgresDemoSessions
from .session import PendingClarification

logger = logging.getLogger("sqlmate.web")

# 过期清理节流：请求与健康检查可能并发触发，默认 10 分钟内只清一次。
PRUNE_MIN_INTERVAL_S = 600.0
_prune_lock = threading.Lock()
_last_prune_at = 0.0


class SessionGraphError(RuntimeError):
    """在线入口的结构化错误；``code`` 直接下发给前端。"""

    code = ERR_SESSION_GRAPH
    message = "会话恢复失败"

    def __init__(self, message: str | None = None) -> None:
        text = message or self.message
        super().__init__(text)
        self.message = text


class SessionNotFound(SessionGraphError):
    code = ERR_SESSION_NOT_FOUND
    message = "会话已失效，请重新提问"


class NoPendingClarification(SessionGraphError):
    code = ERR_NO_PENDING_CLARIFICATION
    message = "当前没有待确认的澄清问题"


class SlotMismatch(SessionGraphError):
    code = ERR_SLOT_MISMATCH
    message = "澄清槽位与当前问题不一致"


class InvalidOption(SessionGraphError):
    code = ERR_INVALID_OPTION
    message = "选项不在澄清协议内"


@dataclass(frozen=True)
class GraphOutcome:
    """一次图调用的结果：要么终态结果，要么挂在待作答的澄清中断处。"""

    result: ClarifyResult | None
    first: FirstTurn | None
    pending: PendingClarification | None
    planning: bool = False


def graph_enabled(settings: Settings) -> bool:
    return bool(settings.session_dsn)


def run_question(
    settings: Settings,
    session_id: str,
    question: str,
    customer_unique_id: str | None,
    *,
    on_phase: PhaseHook | None = None,
) -> GraphOutcome:
    """首问：跑检测 + 基线生成，命中歧义则停在中断处等待作答。"""
    dsn = _dsn(settings)
    with session_checkpointer(dsn) as saver:
        graph = build_graph(saver, knowledge_lookup=KnowledgeLookup(settings)) if settings.knowledge_enabled else build_graph(saver)
        config = _config(session_id)
        # 同一会话未作答又提新问题：按阶段 6 语义丢弃旧中断，只保留新问题。
        if graph.get_state(config).interrupts:
            saver.delete_thread(session_id)
        update: dict[str, Any] = {
            "question": question,
            "customer_unique_id": customer_unique_id,
            "business_semantics": True,
            "planning_limits": PlanningLimits.from_settings(settings).model_dump() if settings.planning_enabled else None,
            "statement_timeout_ms": settings.web_sandbox_timeout_ms,
            "max_rows": settings.web_sandbox_max_rows,
        }
        _invoke(graph, update, config, on_phase)
        return _outcome(graph, config)


def resume_question(
    settings: Settings,
    session_id: str,
    slot: str,
    option_id: str,
    *,
    on_phase: PhaseHook | None = None,
) -> GraphOutcome:
    """作答：校验会话、槽位与选项后从持久化中断点续跑第二轮。"""
    dsn = _dsn(settings)
    with session_checkpointer(dsn) as saver:
        graph = build_graph(saver, knowledge_lookup=KnowledgeLookup(settings)) if settings.knowledge_enabled else build_graph(saver)
        config = _config(session_id)
        snapshot = graph.get_state(config)
        if not snapshot.values and not snapshot.interrupts:
            raise SessionNotFound
        if _expired(snapshot.created_at, settings.session_ttl_s):
            saver.delete_thread(session_id)
            raise SessionNotFound
        question = _interrupt_question(snapshot)
        if question.slot != slot:
            raise SlotMismatch
        if option_id not in {option.id for option in question.options}:
            raise InvalidOption
        _invoke(graph, Command(resume=option_id), config, on_phase)
        return _outcome(graph, config)


def prune_sessions_if_due(settings: Settings, *, now: float | None = None) -> int:
    """按 TTL 清理过期会话；节流并吞异常，清理失败不影响请求。"""
    global _last_prune_at
    dsn = settings.session_dsn
    if not dsn:
        return 0
    current = time.monotonic() if now is None else now
    with _prune_lock:
        if current - _last_prune_at < PRUNE_MIN_INTERVAL_S:
            return 0
        _last_prune_at = current
    try:
        removed = (
            PostgresDemoSessions(dsn, settings.session_ttl_s).prune() if settings.web_d22_enabled
            else prune_expired_sessions(dsn, settings.session_ttl_s)
        )
    except Exception:
        logger.warning("session prune failed", exc_info=True)
        return 0
    if removed:
        logger.info("session prune removed threads=%s", removed)
    return removed


def _dsn(settings: Settings) -> str:
    dsn = settings.session_dsn
    if not dsn:
        raise RuntimeError("未配置 SESSION_DSN，图入口不可用")
    return dsn


def _config(session_id: str) -> RunnableConfig:
    return {"configurable": {"thread_id": session_id}}


def _invoke(
    graph: Any,
    payload: Any,
    config: RunnableConfig,
    on_phase: PhaseHook | None,
) -> None:
    if on_phase is None:
        graph.invoke(payload, config)
        return
    with phase_listener(on_phase):
        graph.invoke(payload, config)


def _outcome(graph: Any, config: RunnableConfig) -> GraphOutcome:
    snapshot = graph.get_state(config)
    values: dict[str, Any] = snapshot.values if isinstance(snapshot.values, dict) else {}
    first_payload = values.get("first")
    first = decode_first(first_payload) if isinstance(first_payload, dict) else None
    result_payload = values.get("result")
    result = decode_result(result_payload) if isinstance(result_payload, dict) else None
    if snapshot.interrupts:
        return GraphOutcome(
            result=None,
            first=first,
            pending=PendingClarification.from_question(_interrupt_question(snapshot)),
        )
    if result is None:
        raise RuntimeError("图调用结束但缺少终态结果")
    return GraphOutcome(
        result=result, first=first, pending=None, planning=values.get("planning_limits") is not None,
    )


def _interrupt_question(snapshot: Any) -> ClarificationQuestion:
    """取当前中断载荷里的澄清问题；没有待作答时给出结构化错误。"""
    if not snapshot.interrupts:
        raise NoPendingClarification
    payload = snapshot.interrupts[0].value
    if not isinstance(payload, dict):
        raise RuntimeError("中断载荷格式异常")
    question = decode_question(payload)
    assert question is not None
    return question


def _expired(created_at: str | None, ttl_s: int) -> bool:
    """按最新 checkpoint 时间判定会话过期；时间无法解析时按未过期处理。"""
    if created_at is None:
        return False
    try:
        stamp = datetime.fromisoformat(created_at)
    except ValueError:
        return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - stamp).total_seconds() > ttl_s


__all__ = [
    "GraphOutcome",
    "InvalidOption",
    "NoPendingClarification",
    "PRUNE_MIN_INTERVAL_S",
    "SessionGraphError",
    "SessionNotFound",
    "SlotMismatch",
    "graph_enabled",
    "prune_sessions_if_due",
    "resume_question",
    "run_question",
]
