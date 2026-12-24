"""D22 会话状态。通过行锁串行处理同一会话的更新与恢复。"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .memory_preferences import PendingPreference
from .session_authorization import AuthorizedQuery, ProtectedSession, QueryPolicy


@dataclass(frozen=True)
class DemoSession:
    session_id: str
    report_id: str
    query: AuthorizedQuery
    interaction_id: str
    awaiting_answer: bool
    pending_preference: PendingPreference | None = None


class PostgresDemoSessions:
    def __init__(self, dsn: str, ttl_s: int) -> None:
        self._dsn = dsn
        self._ttl_s = ttl_s

    @contextmanager
    def transaction(self) -> Generator[psycopg.Cursor[dict[str, Any]], None, None]:
        with psycopg.connect(self._dsn) as conn, conn.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT set_config('lock_timeout', '5s', true)")
            yield cursor

    def load(self, cursor: psycopg.Cursor[dict[str, Any]], session_id: str) -> DemoSession | None:
        cursor.execute(
            """
            SELECT session_id, report_id, scope, sensitive, account, owner_id, binding_version,
                   interaction_id, awaiting_answer, pending_preference
            FROM session_state.demo_sessions
            WHERE session_id = %s AND updated_at >= now() - make_interval(secs => %s)
            FOR UPDATE
            """,
            (session_id, self._ttl_s),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        scope = row["scope"]
        protected = None
        if row["account"] is not None:
            protected = ProtectedSession(
                row["account"], row["owner_id"], row["binding_version"], QueryPolicy(scope, row["sensitive"]),
            )
        pending = None
        if protected is not None and (raw := row["pending_preference"]) is not None:
            pending = PendingPreference(
                raw["confirmation_id"], session_id, protected, raw["key"], raw["value"], raw["revision"],
            )
        customer_id = protected.owner_id if protected is not None and scope == "customer" else None
        query = AuthorizedQuery(scope, customer_id, protected, row["sensitive"])
        return DemoSession(session_id, row["report_id"], query, row["interaction_id"], row["awaiting_answer"], pending)

    def insert(self, cursor: psycopg.Cursor[dict[str, Any]], session: DemoSession) -> None:
        owner = session.query.protected_session
        cursor.execute(
            """
            INSERT INTO session_state.demo_sessions
                (session_id, account, owner_id, binding_version, report_id, scope, sensitive,
                 interaction_id, awaiting_answer)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                session.session_id, owner.account if owner else None, owner.owner_id if owner else None,
                owner.binding_version if owner else None, session.report_id, session.query.scope,
                session.query.sensitive, session.interaction_id, session.awaiting_answer,
            ),
        )

    def update(self, cursor: psycopg.Cursor[dict[str, Any]], session: DemoSession) -> None:
        pending = session.pending_preference
        payload = Jsonb({
            "confirmation_id": pending.confirmation_id, "key": pending.key,
            "value": pending.value, "revision": pending.revision,
        }) if pending is not None else None
        cursor.execute(
            """
            UPDATE session_state.demo_sessions
            SET report_id = %s, scope = %s, sensitive = %s, interaction_id = %s,
                awaiting_answer = %s, pending_preference = %s, updated_at = clock_timestamp()
            WHERE session_id = %s
            """,
            (
                session.report_id, session.query.scope, session.query.sensitive, session.interaction_id,
                session.awaiting_answer, payload, session.session_id,
            ),
        )

    def prune(self) -> int:
        with self.transaction() as cursor:
            cursor.execute(
                "DELETE FROM session_state.demo_sessions WHERE updated_at < now() - make_interval(secs => %s)",
                (self._ttl_s,),
            )
            return cursor.rowcount

    def probe(self) -> None:
        with self.transaction() as cursor:
            cursor.execute("SELECT 1 FROM session_state.demo_sessions LIMIT 1")
            cursor.execute("SELECT 1 FROM session_state.memory_preferences LIMIT 1")
