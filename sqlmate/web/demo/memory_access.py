"""D22 的服务端操作入口，使用进程内会话验证授权链。"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import uuid4

from .memory_preferences import MemoryPreferences
from ..sessions.session import PendingClarification, Session, SessionStore
from .session_authorization import AuthorizedQuery, QueryPolicy, SessionAuthorization


@dataclass(frozen=True)
class AuthorizedInteraction:
    session_id: str
    interaction_id: str
    query: AuthorizedQuery


class MemoryAccess:
    def __init__(
        self,
        sessions: SessionStore,
        authorization: SessionAuthorization,
        preferences: MemoryPreferences,
    ) -> None:
        self._sessions = sessions
        self._authorization = authorization
        self._preferences = preferences

    def begin_query(
        self,
        token: str | None,
        policy: QueryPolicy | None,
        *,
        session_id: str | None = None,
        requested_customer_id: str | None = None,
        sensitive_access_granted: bool = False,
    ) -> AuthorizedInteraction | None:
        """策略和独立数据授权来自可信调用方。只有服务器能创建会话 ID。"""
        with self._sessions.locked_session(session_id) as session:
            query = self._authorization.authorize_query(
                token, policy, requested_customer_id=requested_customer_id,
                sensitive_access_granted=sensitive_access_granted,
            )
            if query is None:
                return None
            if session_id is None:
                session = self._sessions.ensure()
            elif (
                session is None or session.authorized_query is None
                or not session.authorized_query.same_session_owner(query)
            ):
                return None
            return self._start_interaction(session, query)

    def set_clarification(
        self, interaction: AuthorizedInteraction, pending: PendingClarification
    ) -> bool:
        """由查询流程发布，较早一轮的结果不能覆盖当前澄清。"""
        with self._sessions.locked_session(interaction.session_id) as session:
            if session is None or session.interaction_id != interaction.interaction_id:
                return False
            self._sessions.set_pending(session, pending)
            return True

    def resume_clarification(
        self,
        token: str | None,
        session_id: str,
        interaction_id: str,
        slot: str,
        option_id: str,
        *,
        sensitive_access_granted: bool = False,
    ) -> tuple[AuthorizedInteraction, PendingClarification] | None:
        with self._sessions.locked_session(session_id) as session:
            if session is None or session.authorized_query is None:
                return None
            stored = session.authorized_query
            if stored.protected_session is not None:
                query = self._authorization.authorize_resume(
                    token, stored.protected_session, sensitive_access_granted=sensitive_access_granted,
                )
            elif stored.scope == "global" and not stored.sensitive:
                # 匿名续跑只适用于公开全局问答，且只使用服务器签发的随机会话 ID。
                query = stored
            else:
                return None
            pending = session.pending
            if (
                query is None or session.interaction_id != interaction_id or pending is None
                or pending.slot != slot or not any(option["id"] == option_id for option in pending.options)
            ):
                return None
            return self._start_interaction(session, query), pending

    def propose_preference(
        self, token: str | None, session_id: str, interaction_id: str, key: str, value: str
    ) -> str | None:
        with self._sessions.locked_session(session_id) as session:
            if session is None or session.interaction_id != interaction_id or session.authorized_query is None:
                return None
            pending = self._preferences.propose(
                token, session_id, session.authorized_query.protected_session, key, value,
            )
            if pending is None:
                return None
            session.pending_preference = pending
            self._sessions.touch(session)
            return pending.confirmation_id

    def confirm_preference(self, token: str | None, session_id: str, confirmation_id: str) -> bool:
        with self._sessions.locked_session(session_id) as session:
            if session is None or session.authorized_query is None:
                return False
            confirmed = self._preferences.confirm(
                token, session_id, session.authorized_query.protected_session,
                session.pending_preference, confirmation_id,
            )
            if confirmed:
                self._sessions.touch(session)
            return confirmed

    def reject_preference(self, token: str | None, session_id: str, confirmation_id: str) -> bool:
        with self._sessions.locked_session(session_id) as session:
            if session is None or session.authorized_query is None or session.pending_preference is None:
                return False
            if session.pending_preference.confirmation_id != confirmation_id:
                return False
            if not self._authorization.owns_session(token, session.authorized_query.protected_session):
                return False
            session.pending_preference = None
            self._sessions.touch(session)
            return True

    def view_preferences(self, token: str | None) -> dict[str, str] | None:
        return self._preferences.view(token)

    def delete_preference(self, token: str | None, key: str) -> bool:
        return self._preferences.delete(token, key)

    def _start_interaction(self, session: Session, query: AuthorizedQuery) -> AuthorizedInteraction:
        session.authorized_query = query
        session.interaction_id = uuid4().hex
        session.pending_preference = None
        self._sessions.set_pending(session, None)
        return AuthorizedInteraction(session.session_id, session.interaction_id, query)
