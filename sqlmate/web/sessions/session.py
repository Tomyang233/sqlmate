"""进程内会话存储（阶段 6.0；阶段 7.3 起作为图入口的对照实现保留）。

会话只保存当前进程的问答上下文：待答澄清、上次问题与身份、已完成的轮次结果。
配置 ``SESSION_DSN`` 时在线入口改用 ``session_graph``（LangGraph + PG checkpointer），
刷新 / 重启 / 多 worker 可恢复；本模块则作为未配置时的降级实现，同时也是
双实现 A/B 的对照侧。
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Literal, TypeGuard

from sqlmate.agent.clarify.detect import DetectionResult
from sqlmate.agent.clarify.loop import FirstTurn
from sqlmate.agent.planning.loop import PlanningLimits
from sqlmate.agent.clarify.protocol import ClarificationQuestion, ClarificationSlot

if TYPE_CHECKING:
    from ..demo.memory_preferences import PendingPreference
    from ..demo.session_authorization import AuthorizedQuery

DEFAULT_TTL_S = 2 * 60 * 60.0
DEFAULT_MAX_SESSIONS = 100
MAX_HISTORY = 10
MAX_SESSION_ID_LENGTH = 64


@dataclass(frozen=True)
class PendingClarification:
    """一次等待用户作答的澄清。

    内存实现（阶段 6）用 ``detection`` 复用同一检测结论；图实现（阶段 7.3）的
    检测结论在 checkpointer 里，``detection`` 为 None，只用于下发 SSE 载荷。
    """

    slot: ClarificationSlot | Literal["customer"]
    question: str
    options: list[dict[str, Any]]
    default_option_id: str
    detection: DetectionResult | None
    first: FirstTurn | None = None
    planning_limits: PlanningLimits | None = None

    @classmethod
    def from_question(
        cls,
        question: ClarificationQuestion,
        detection: DetectionResult | None = None,
    ) -> "PendingClarification":
        return cls(
            slot=question.slot,
            question=question.question,
            options=[option.to_dict() for option in question.options],
            default_option_id=question.default_option_id,
            detection=detection,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "question": self.question,
            "options": self.options,
            "default_option_id": self.default_option_id,
        }


@dataclass
class Session:
    session_id: str
    created_at: float
    last_active_at: float
    question: str | None = None
    customer_unique_id: str | None = None
    pending: PendingClarification | None = None
    history: list[dict[str, Any]] = field(default_factory=list)
    authorized_query: AuthorizedQuery | None = None
    interaction_id: str | None = None
    pending_preference: PendingPreference | None = None


class SessionStore:
    """带 TTL 与容量上限的内存会话表；所有读写都在同一把锁内完成。"""

    def __init__(
        self,
        ttl_s: float = DEFAULT_TTL_S,
        max_sessions: int = DEFAULT_MAX_SESSIONS,
        max_history: int = MAX_HISTORY,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if ttl_s <= 0 or max_sessions < 1:
            raise ValueError("ttl_s 必须为正数，max_sessions 必须 >= 1")
        self._ttl_s = ttl_s
        self._max_sessions = max_sessions
        self._max_history = max_history
        self._clock = clock
        self._lock = threading.RLock()
        self._sessions: dict[str, Session] = {}

    def ensure(self, session_id: str | None = None) -> Session:
        """取已有会话或新建；客户端传入的合法 id 直接沿用，便于刷新后复用。"""
        with self._lock:
            self._prune_locked()
            if session_id and session_id in self._sessions:
                session = self._sessions[session_id]
                session.last_active_at = self._clock()
                return session

            new_id = (
                session_id
                if session_id is not None and valid_session_id(session_id)
                else uuid.uuid4().hex
            )
            while new_id in self._sessions:
                new_id = uuid.uuid4().hex
            if len(self._sessions) >= self._max_sessions:
                oldest = min(self._sessions.values(), key=lambda item: item.last_active_at)
                self._sessions.pop(oldest.session_id, None)
            now = self._clock()
            session = Session(session_id=new_id, created_at=now, last_active_at=now)
            self._sessions[new_id] = session
            return session

    def get(self, session_id: str) -> Session | None:
        with self._lock:
            self._prune_locked()
            session = self._sessions.get(session_id)
            if session is not None:
                session.last_active_at = self._clock()
            return session

    @contextmanager
    def locked_session(self, session_id: str | None) -> Generator[Session | None, None, None]:
        """保持会话查找和授权后的变更原子化，查找本身不延长 TTL。"""
        with self._lock:
            self._prune_locked()
            yield self._sessions.get(session_id) if session_id is not None else None

    def touch(self, session: Session) -> None:
        with self._lock:
            session.last_active_at = self._clock()

    def count(self) -> int:
        with self._lock:
            self._prune_locked()
            return len(self._sessions)

    def clear(self) -> None:
        with self._lock:
            self._sessions.clear()

    def remember_question(
        self,
        session: Session,
        question: str,
        customer_unique_id: str | None,
    ) -> None:
        with self._lock:
            session.question = question
            session.customer_unique_id = customer_unique_id
            session.last_active_at = self._clock()

    def set_pending(self, session: Session, pending: PendingClarification | None) -> None:
        with self._lock:
            session.pending = pending
            session.last_active_at = self._clock()

    def pending(self, session: Session) -> PendingClarification | None:
        with self._lock:
            return session.pending

    def add_history(self, session: Session, result: dict[str, Any]) -> None:
        with self._lock:
            session.history.append(result)
            if len(session.history) > self._max_history:
                del session.history[: -self._max_history]
            session.last_active_at = self._clock()

    def history(self, session: Session) -> list[dict[str, Any]]:
        with self._lock:
            return list(session.history)

    def _prune_locked(self) -> None:
        now = self._clock()
        expired = [
            session_id
            for session_id, session in self._sessions.items()
            if now - session.last_active_at > self._ttl_s
        ]
        for session_id in expired:
            self._sessions.pop(session_id, None)


def valid_session_id(session_id: str | None) -> TypeGuard[str]:
    """会话 id 白名单：只允许字母数字与 ``-`` / ``_``，限制长度。"""
    if not session_id:
        return False
    if len(session_id) > MAX_SESSION_ID_LENGTH:
        return False
    return all(character.isalnum() or character in "-_" for character in session_id)


__all__ = [
    "DEFAULT_MAX_SESSIONS",
    "DEFAULT_TTL_S",
    "PendingClarification",
    "Session",
    "SessionStore",
    "valid_session_id",
]
