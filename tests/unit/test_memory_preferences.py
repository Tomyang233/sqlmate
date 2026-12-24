from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import json
from pathlib import Path
import re
import sqlite3

import pytest

from sqlmate.agent.clarify.protocol import build_question
from sqlmate.orchestration import preference_store
from sqlmate.orchestration.preference_store import PostgresPreferenceStore
from sqlmate.web.demo.demo_identity import DemoIdentity
from sqlmate.web.demo.memory_access import MemoryAccess
from sqlmate.web.demo.memory_preferences import MemoryPreferences
from sqlmate.web.sessions.session import PendingClarification, SessionStore
from sqlmate.web.demo.session_authorization import QueryPolicy, SessionAuthorization

_A = "a" * 32
_B = "b" * 32
_CUSTOMER = QueryPolicy("customer", sensitive=False)
_MIGRATION = Path(__file__).resolve().parents[2] / "db/init/09_session_preferences.sql"


class _SqliteCursor:
    def __init__(self, cursor):
        self._cursor = cursor

    def execute(self, sql, params=()):
        if sql == "SET LOCAL statement_timeout = '1s'":
            return
        self._cursor.execute(sql.replace("%s", "?"), params)

    @property
    def rowcount(self):
        return self._cursor.rowcount

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()


def _bindings(path, *, version=1, enabled=True, customer_b=_B):
    path.write_text(json.dumps({"schema_version": 1, "bindings": [
        {"account": "a", "customer_unique_id": _A, "binding_version": version, "enabled": enabled},
        {"account": "b", "customer_unique_id": customer_b, "binding_version": version, "enabled": True},
    ]}), encoding="utf-8")


@pytest.fixture
def offline(tmp_path, monkeypatch):
    db_path = tmp_path / "session.db"

    @contextmanager
    def connect_session():
        with closing(sqlite3.connect(":memory:")) as conn, conn:
            conn.execute("ATTACH DATABASE ? AS session_state", (str(db_path),))
            yield conn

    # SQLite 运行相同的建表及数据语句。PostgreSQL 角色授权由迁移静态检查覆盖。
    migration = re.sub(r"^GRANT [^;]+;\n", "", _MIGRATION.read_text(encoding="utf-8"), flags=re.M)
    with connect_session() as conn:
        conn.executescript(migration)
        conn.executescript(migration)

    class _SessionConnection:
        def __init__(self, conn):
            self._conn = conn

        @contextmanager
        def cursor(self):
            with closing(self._conn.cursor()) as cur:
                yield _SqliteCursor(cur)

    @contextmanager
    def connect(dsn, *, connect_timeout=None):
        assert dsn == "offline-session"
        assert connect_timeout in (None, 2)
        with connect_session() as conn:
            yield _SessionConnection(conn)

    monkeypatch.setattr(preference_store.psycopg, "connect", connect)
    pool = tmp_path / "pool.json"
    pool.write_text(json.dumps({"customers": [
        {"account": "a", "customer_unique_id": _A},
        {"account": "b", "customer_unique_id": _B},
    ]}), encoding="utf-8")
    config = tmp_path / "bindings.json"
    _bindings(config)
    identity = DemoIdentity(key=b"A" * 32, bindings_path=config, customer_pool_path=pool)
    store = PostgresPreferenceStore("offline-session")
    return MemoryPreferences(identity, store), identity, store, config


def _session(identity, token):
    query = SessionAuthorization(identity).authorize_query(token, _CUSTOMER)
    assert query is not None and query.protected_session is not None
    return query.protected_session


def _propose(service, token, session, key, value):
    pending = service.propose(token, "first-session", session, key, value)
    assert pending is not None
    return pending


def _confirm(service, token, pending):
    return service.confirm(token, pending.session_id, pending.session, pending, pending.confirmation_id)


def test_access_uses_current_owned_session_and_interaction_for_clarification(offline):
    service, identity, _, _ = offline
    sessions = SessionStore()
    access = MemoryAccess(sessions, SessionAuthorization(identity), service)
    a, b = identity.issue("a"), identity.issue("b")
    first = access.begin_query(a, _CUSTOMER)
    assert first is not None and first.query.customer_unique_id == _A
    assert access.begin_query(a, _CUSTOMER, session_id="client-chosen") is None
    assert access.begin_query(a, _CUSTOMER, session_id=first.session_id, requested_customer_id=_B) is None
    assert access.begin_query(b, _CUSTOMER, session_id=first.session_id) is None
    assert access.begin_query(None, QueryPolicy("global", False), session_id=first.session_id) is None
    assert access.begin_query(a, _CUSTOMER, session_id=sessions.ensure("legacy").session_id) is None

    pending = PendingClarification.from_question(build_question("sales_amount"))
    assert access.set_clarification(first, pending)
    answer = (first.session_id, first.interaction_id, "sales_amount", "goods_only")
    assert access.resume_clarification(b, *answer) is None
    assert access.resume_clarification(a, *answer[:-1], "payment_value") is None
    second = access.begin_query(a, _CUSTOMER, session_id=first.session_id)
    assert second is not None and second.interaction_id != first.interaction_id
    assert not access.set_clarification(first, pending)
    assert access.set_clarification(second, pending)
    assert access.resume_clarification(a, *answer) is None
    resumed = access.resume_clarification(a, second.session_id, second.interaction_id, *answer[2:])
    assert resumed is not None and resumed[1] == pending and resumed[0].query == first.query
    assert access.resume_clarification(a, second.session_id, second.interaction_id, *answer[2:]) is None


def test_access_confirmation_uses_only_current_server_held_candidate(offline):
    service, identity, store, _ = offline
    access = MemoryAccess(SessionStore(), SessionAuthorization(identity), service)
    a, b = identity.issue("a"), identity.issue("b")
    first = access.begin_query(a, _CUSTOMER)
    second = access.begin_query(a, _CUSTOMER)
    assert first is not None and second is not None
    sid, turn = first.session_id, first.interaction_id
    candidate = access.propose_preference(a, sid, turn, "time_range", "rolling_30d")
    assert candidate is not None and access.view_preferences(a) == {}
    assert access.propose_preference(b, sid, turn, "time_range", "calendar_month") is None
    assert not access.confirm_preference(b, sid, candidate)
    assert not access.confirm_preference(a, second.session_id, candidate)
    assert not access.reject_preference(b, sid, candidate)
    assert access.reject_preference(a, sid, candidate)
    assert not access.confirm_preference(a, sid, candidate)
    assert store.revision((_A, "a", 1), "time_range") == 0

    candidate = access.propose_preference(a, sid, turn, "time_range", "rolling_30d")
    assert candidate is not None and access.confirm_preference(a, sid, candidate)
    assert access.confirm_preference(a, sid, candidate)
    assert store.revision((_A, "a", 1), "time_range") == 1
    assert access.view_preferences(a) == {"time_range": "rolling_30d"}
    assert access.view_preferences(b) == {}
    assert access.delete_preference(b, "time_range")
    assert access.view_preferences(a) == {"time_range": "rolling_30d"}
    candidate = access.propose_preference(a, sid, turn, "time_range", "calendar_month")
    assert candidate is not None and access.confirm_preference(a, sid, candidate)
    assert access.view_preferences(a) == {"time_range": "calendar_month"}
    assert access.delete_preference(a, "time_range")
    assert access.view_preferences(a) == {} and not access.confirm_preference(a, sid, candidate)


def test_access_candidate_expires_on_next_question_or_session_expiry(offline):
    service, identity, _, _ = offline
    now = [1000.0]
    access = MemoryAccess(SessionStore(ttl_s=10, clock=lambda: now[0]), SessionAuthorization(identity), service)
    a, b = identity.issue("a"), identity.issue("b")
    first = access.begin_query(a, _CUSTOMER)
    assert first is not None
    sid, turn = first.session_id, first.interaction_id
    candidate = access.propose_preference(a, sid, turn, "time_range", "rolling_30d")
    second = access.begin_query(a, _CUSTOMER, session_id=sid)
    assert candidate is not None and second is not None
    assert not access.confirm_preference(a, sid, candidate)
    assert access.propose_preference(a, sid, turn, "time_range", "rolling_30d") is None
    candidate = access.propose_preference(a, sid, second.interaction_id, "time_range", "rolling_30d")
    assert candidate is not None
    now[0] += 9
    assert not access.confirm_preference(b, sid, candidate)
    now[0] += 2
    assert not access.confirm_preference(a, sid, candidate)
    assert access.begin_query(a, _CUSTOMER, session_id=sid) is None
    assert access.view_preferences(a) == {}


def test_access_rechecks_revocation_before_any_protected_operation(offline, monkeypatch):
    service, identity, store, config = offline
    access = MemoryAccess(SessionStore(), SessionAuthorization(identity), service)
    token = identity.issue("a")
    question = access.begin_query(token, _CUSTOMER)
    assert question is not None
    sid, turn = question.session_id, question.interaction_id
    assert access.set_clarification(question, PendingClarification.from_question(build_question("time_range")))
    candidate = access.propose_preference(token, sid, turn, "time_range", "rolling_30d")
    assert candidate is not None
    _bindings(config, version=2, enabled=False)

    def unexpected_store_access(*args):
        pytest.fail("没有可用身份的操作和全局查询均不应访问偏好存储")

    for method in ("confirm", "view", "delete", "revision"):
        monkeypatch.setattr(store, method, unexpected_store_access)
    assert access.begin_query(token, _CUSTOMER) is None
    assert access.resume_clarification(token, sid, turn, "time_range", "rolling_30d") is None
    assert access.propose_preference(token, sid, turn, "time_range", "rolling_30d") is None
    assert not access.confirm_preference(token, sid, candidate)
    assert access.view_preferences(token) is None and not access.delete_preference(token, "time_range")
    public = QueryPolicy("global", False)
    assert access.begin_query(token, public, session_id=sid) is None
    fallback = access.begin_query(token, public)
    assert fallback is not None and fallback.session_id != sid
    assert fallback.query.customer_unique_id is None and fallback.query.memory_owner_id is None
    assert access.set_clarification(fallback, PendingClarification.from_question(build_question("time_range")))
    assert access.resume_clarification(
        None, fallback.session_id, fallback.interaction_id, "time_range", "rolling_30d"
    ) is not None


@pytest.mark.parametrize("scope", ["global", "customer"])
def test_access_sensitive_query_and_resume_require_separate_permission(offline, scope):
    service, identity, _, _ = offline
    access = MemoryAccess(SessionStore(), SessionAuthorization(identity), service)
    token = identity.issue("a")
    sensitive = QueryPolicy(scope, True)
    assert access.begin_query(token, sensitive) is None
    question = access.begin_query(token, sensitive, sensitive_access_granted=True)
    assert question is not None and question.query.memory_owner_id == (None if scope == "global" else _A)
    pending = PendingClarification.from_question(build_question("time_range"))
    assert access.set_clarification(question, pending)
    answer = (question.session_id, question.interaction_id, "time_range", "rolling_30d")
    assert access.resume_clarification(token, *answer) is None
    assert access.resume_clarification(None, *answer, sensitive_access_granted=True) is None
    assert access.resume_clarification(token, *answer, sensitive_access_granted=True) is not None

    if scope == "global":
        independently_authorized = access.begin_query(None, sensitive, sensitive_access_granted=True)
        assert independently_authorized is not None
        assert access.set_clarification(independently_authorized, pending)
        assert access.resume_clarification(
            None, independently_authorized.session_id, independently_authorized.interaction_id, *answer[2:]
        ) is None


def test_only_confirmed_preference_is_visible_in_an_independent_session(offline):
    service, identity, store, _ = offline
    token = identity.issue("a")
    session = _session(identity, token)
    pending = _propose(service, token, session, "time_range", "rolling_30d")
    assert service.view(token) == {}
    assert store.revision((_A, "a", 1), "time_range") == 0
    assert not service.confirm(token, "first-session", session, None, pending.confirmation_id)
    assert _confirm(service, token, pending)

    token_in_second_session = identity.issue("a")
    sessions = {"first-session": session, "second-session": _session(identity, token_in_second_session)}
    assert SessionAuthorization(identity).authorize_resume(token_in_second_session, sessions["second-session"])
    different_service = MemoryPreferences(identity, PostgresPreferenceStore("offline-session"))
    assert different_service.view(token_in_second_session) == {"time_range": "rolling_30d"}


def test_wrong_interaction_confirmation_or_preference_value_is_rejected(offline):
    service, identity, _, _ = offline
    token = identity.issue("a")
    session = _session(identity, token)
    assert service.propose(token, "first-session", session, "amount_basis", "with_freight") is None
    assert service.propose(token, "first-session", session, "preferred_customer", _B) is None
    pending = _propose(service, token, session, "preferred_customer", _A)
    assert not service.confirm(token, "second-session", session, pending, pending.confirmation_id)
    assert not service.confirm(token, "first-session", session, pending, "other-confirmation")
    assert service.view(token) == {}
    assert _confirm(service, token, pending)
    assert service.view(token) == {"preferred_customer": _A}


def test_confirm_replaces_only_selected_key_and_cannot_replay_older_value(offline):
    service, identity, store, _ = offline
    token = identity.issue("a")
    session = _session(identity, token)
    original = _propose(service, token, session, "amount_basis", "item_price")
    assert _confirm(service, token, original)
    assert _confirm(service, token, original)
    assert store.revision((_A, "a", 1), "amount_basis") == 1
    assert _confirm(service, token, _propose(service, token, session, "sales_amount", "with_freight"))
    stale = _propose(service, token, session, "amount_basis", "item_price")
    replacement = _propose(service, token, session, "amount_basis", "payment_value")
    assert service.view(token)["amount_basis"] == "item_price"
    assert _confirm(service, token, replacement)
    assert _confirm(service, token, replacement)
    assert not _confirm(service, token, original)
    assert not _confirm(service, token, stale)
    assert service.view(token) == {"amount_basis": "payment_value", "sales_amount": "with_freight"}
    assert store.revision((_A, "a", 1), "amount_basis") == 2


@pytest.mark.parametrize("has_existing_value", [False, True])
def test_delete_hides_the_value_and_invalidates_pending_confirmations(offline, has_existing_value):
    service, identity, _, _ = offline
    token = identity.issue("a")
    session = _session(identity, token)
    if has_existing_value:
        saved = _propose(service, token, session, "time_range", "calendar_month")
        assert _confirm(service, token, saved)
    pending = _propose(service, token, session, "time_range", "rolling_30d")
    assert service.delete(token, "time_range")
    assert service.delete(token, "time_range")
    assert not _confirm(service, token, pending)
    if has_existing_value:
        assert not _confirm(service, token, saved)
    assert service.view(token) == {}
    assert _confirm(service, token, _propose(service, token, session, "time_range", "rolling_30d"))
    assert service.view(token) == {"time_range": "rolling_30d"}


def test_concurrent_retries_write_only_once(offline):
    service, identity, store, _ = offline
    token = identity.issue("a")
    pending = _propose(service, token, _session(identity, token), "time_range", "rolling_30d")
    with ThreadPoolExecutor(max_workers=2) as executor:
        confirmations = [executor.submit(_confirm, service, token, pending) for _ in range(2)]
        assert all(result.result() for result in confirmations)
    assert store.revision((_A, "a", 1), "time_range") == 1


def test_concurrent_different_confirmations_have_one_winner(offline):
    service, identity, store, _ = offline
    token = identity.issue("a")
    session = _session(identity, token)
    choices = [
        _propose(service, token, session, "time_range", value)
        for value in ("rolling_30d", "calendar_month")
    ]
    with ThreadPoolExecutor(max_workers=2) as executor:
        attempts = [executor.submit(_confirm, service, token, choice) for choice in choices]
        applied = [choice.value for choice, result in zip(choices, attempts) if result.result()]
    assert len(applied) == 1
    assert service.view(token) == {"time_range": applied[0]}
    assert store.revision((_A, "a", 1), "time_range") == 1


def test_cross_user_reads_deletes_and_confirmation_are_isolated(offline):
    service, identity, _, _ = offline
    token_a = identity.issue("a")
    token_b = identity.issue("b")
    session_a = _session(identity, token_a)
    saved = _propose(service, token_a, session_a, "time_range", "calendar_month")
    assert _confirm(service, token_a, saved)
    pending = _propose(service, token_a, session_a, "time_range", "rolling_30d")
    assert not _confirm(service, token_b, pending)
    assert service.propose(token_b, "first-session", session_a, "time_range", "rolling_30d") is None
    assert service.view(token_b) == {}
    assert service.delete(token_b, "time_range")
    assert service.view(token_a) == {"time_range": "calendar_month"}
    assert service.view(None) is None
    assert not service.delete(None, "time_range")


@pytest.mark.parametrize("reassigned", [False, True])
def test_revocation_archives_preferences_outside_the_current_binding(offline, reassigned):
    service, identity, store, config = offline
    old_token = identity.issue("a")
    session = _session(identity, old_token)
    saved = _propose(service, old_token, session, "time_range", "calendar_month")
    assert _confirm(service, old_token, saved)
    pending = _propose(service, old_token, session, "time_range", "rolling_30d")
    _bindings(config, version=2, enabled=False, customer_b=_A if reassigned else _B)
    assert service.view(old_token) is None
    assert not service.delete(old_token, "time_range")
    assert not _confirm(service, old_token, pending)

    if reassigned:
        new_token = identity.issue("b")
    else:
        _bindings(config, version=3)
        new_token = identity.issue("a")
    assert service.view(new_token) == {}
    assert not _confirm(service, new_token, pending)
    new_session = _session(identity, new_token)
    assert _confirm(service, new_token, _propose(service, new_token, new_session, "time_range", "rolling_30d"))
    assert service.view(new_token) == {"time_range": "rolling_30d"}
    assert store.view((_A, "a", 1)) == {"time_range": "calendar_month"}
