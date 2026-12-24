"""Web 演示的 D22 授权入口，复用签名绑定与偏好服务。"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any
from uuid import uuid4

import psycopg

from sqlmate.execution.sandbox import SandboxResult
from sqlmate.agent.memory_trace import MemoryDecision
from sqlmate.orchestration.preference_store import PostgresPreferenceStore
from sqlmate.settings import Settings

from .demo_identity import DemoIdentity
from .demo_reports import (
    DELEGATED_ORDER_POLICY, DemoReport, DemoRequest, delegated_report, delegated_request,
    find_request, is_delegated_report, stored_report,
)
from .demo_session_store import DemoSession, PostgresDemoSessions
from .memory_preferences import MemoryPreferences, QueryPreferences
from ..sessions.session import PendingClarification
from .session_authorization import DelegatedOrderGrant, QueryPolicy, SessionAuthorization
from ..sessions.session_graph import (
    InvalidOption,
    NoPendingClarification,
    SessionGraphError,
    SessionNotFound,
    SlotMismatch,
)

_SESSION_ID = re.compile(r"[0-9a-f]{32}")


class DemoQueryDenied(SessionGraphError):
    code = "demo_query_denied"
    message = "查询未获授权。当前可用模板为「近一月热销商品」和「本人订单」。"


@dataclass(frozen=True)
class DemoOutcome:
    session_id: str
    interaction_id: str
    pending: PendingClarification | None = None
    execution: SandboxResult | None = None
    memory_decision: MemoryDecision | None = None
    candidate_ref: int | None = None
    suggested_candidate_ref: int | None = None


class DemoAccess:
    def __init__(
        self, settings: Settings,
        *, sensitive_access: Callable[[str | None, DemoReport], bool] | None = None,
        delegated_orders: DelegatedOrderGrant | None = None,
    ) -> None:
        if not settings.session_dsn:
            raise ValueError("D22 演示需要 PostgreSQL 会话库")
        self._settings = settings
        self._store = PostgresDemoSessions(settings.session_dsn, settings.session_ttl_s)
        identity = DemoIdentity(
            key=settings.web_d22_signing_key.get_secret_value().encode(),
            bindings_path=settings.web_d22_bindings_path,
            customer_pool_path=settings.web_d22_customer_pool_path,
        )
        self._auth = SessionAuthorization(identity)
        self._delegated_orders = delegated_orders
        self._preferences = MemoryPreferences(
            identity, PostgresPreferenceStore(settings.session_dsn),
            secondary_for=delegated_orders.secondary_for if delegated_orders is not None else None,
        )
        self._sensitive_access = sensitive_access

    def begin_query(
        self, token: str | None, question: str, session_id: str | None, requested_customer_id: str | None,
    ) -> DemoOutcome:
        request = find_request(question)
        delegation = self._delegated_orders
        delegated_form = delegated_request(question) if request is None and delegation is not None else None
        if request is None and (delegated_form is None or requested_customer_id is not None):
            raise DemoQueryDenied
        policy = request.report.policy if request is not None else DELEGATED_ORDER_POLICY
        with self._store.transaction() as cursor:
            previous = self._load(cursor, session_id) if session_id is not None else None
            query = self._auth.authorize_query(
                token, policy, requested_customer_id=requested_customer_id,
                sensitive_access_granted=request is not None and self._can_read_sensitive(token, request.report),
            )
            if previous is not None:
                if query is None or not previous.query.same_session_owner(query):
                    raise SessionNotFound
            elif query is None:
                raise DemoQueryDenied
            if request is None:
                assert delegation is not None and delegated_form is not None
                report = delegated_report(delegation, query)
                if report is None:
                    raise DemoQueryDenied
                allow_default, explicit = delegated_form
                if explicit is not None and explicit not in dict(report.customer_choices):
                    raise DemoQueryDenied
                request = DemoRequest(report, explicit_option_id=explicit, allow_memory_default=allow_default)
            report = request.report
            enabled = self._settings.web_d22_memory_enabled
            eligible = query.memory_owner_id is not None
            preferences = QueryPreferences({})
            if request.uses_preferences(enabled=enabled, eligible=eligible):
                preferences = self._preferences.for_query(token, query)
            answer, pending, decision = request.resolve(preferences, enabled=enabled, eligible=eligible)
            session = DemoSession(
                session_id or uuid4().hex, report.id, query, uuid4().hex, pending is not None,
            )
            if previous is None:
                self._store.insert(cursor, session)
            else:
                self._store.update(cursor, session)
            if pending is not None:
                suggested_ref = (
                    report.candidate_ref(pending.options[0]["id"]) if decision.status == "ranked" else None
                )
                return DemoOutcome(
                    session.session_id, session.interaction_id, pending=pending,
                    memory_decision=decision, suggested_candidate_ref=suggested_ref,
                )
            result = report.execute(self._settings, query, answer)
            return DemoOutcome(
                session.session_id, session.interaction_id, execution=result,
                memory_decision=decision, candidate_ref=report.candidate_ref(answer),
            )

    def resume_clarification(
        self, token: str | None, session_id: str, interaction_id: str | None, slot: str, option_id: str,
    ) -> DemoOutcome:
        with self._store.transaction() as cursor:
            session = self._load(cursor, session_id)
            report = stored_report(session.report_id)
            delegation = self._delegated_orders
            is_delegated = delegation is not None and is_delegated_report(session.report_id)
            if report is None and not is_delegated:
                raise SessionNotFound
            policy = report.policy if report is not None else DELEGATED_ORDER_POLICY
            if policy != QueryPolicy(session.query.scope, session.query.sensitive):
                raise SessionNotFound
            query = self._auth.authorize_resume(
                token, session.query.protected_session,
                sensitive_access_granted=report is not None and self._can_read_sensitive(token, report),
            )
            if query is None:
                raise SessionNotFound
            if report is None and delegation is not None:
                report = delegated_report(delegation, query, stored_id=session.report_id)
            if report is None:
                raise SessionNotFound
            if not session.awaiting_answer or session.interaction_id != interaction_id or report.clarification is None:
                raise NoPendingClarification
            pending = report.clarification
            if slot != pending.slot:
                raise SlotMismatch
            if not any(option["id"] == option_id for option in pending.options):
                raise InvalidOption
            result = report.execute(self._settings, query, option_id)
            if result.ok:
                session = replace(session, awaiting_answer=False, interaction_id=uuid4().hex, pending_preference=None)
                self._store.update(cursor, session)
            return DemoOutcome(
                session.session_id, session.interaction_id, execution=result,
                candidate_ref=report.candidate_ref(option_id),
            )

    def propose_preference(
        self, token: str | None, session_id: str, interaction_id: str, key: str, value: str,
    ) -> str | None:
        with self._store.transaction() as cursor:
            session = self._load(cursor, session_id)
            if session.interaction_id != interaction_id:
                return None
            pending = self._preferences.propose(token, session_id, session.query.protected_session, key, value)
            if pending is None:
                return None
            self._store.update(cursor, replace(session, pending_preference=pending))
            return pending.confirmation_id

    def confirm_preference(self, token: str | None, session_id: str, confirmation_id: str) -> bool:
        with self._store.transaction() as cursor:
            session = self._load(cursor, session_id)
            return self._preferences.confirm(
                token, session_id, session.query.protected_session, session.pending_preference, confirmation_id,
            )

    def reject_preference(self, token: str | None, session_id: str, confirmation_id: str) -> bool:
        with self._store.transaction() as cursor:
            session = self._load(cursor, session_id)
            pending = session.pending_preference
            if pending is None or pending.confirmation_id != confirmation_id:
                return False
            if not self._auth.owns_session(token, session.query.protected_session):
                return False
            self._store.update(cursor, replace(session, pending_preference=None))
            return True

    def view_preferences(self, token: str | None) -> dict[str, str] | None:
        return self._preferences.view(token)

    def delete_preference(self, token: str | None, key: str) -> bool:
        return self._preferences.delete(token, key)

    def _load(self, cursor: psycopg.Cursor[dict[str, Any]], session_id: str) -> DemoSession:
        session = self._store.load(cursor, session_id) if _SESSION_ID.fullmatch(session_id) else None
        if session is None:
            raise SessionNotFound
        return session

    def _can_read_sensitive(self, token: str | None, report: DemoReport) -> bool:
        return report.policy.sensitive is True and self._sensitive_access is not None and self._sensitive_access(token, report)
