from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import replace

import psycopg
import pytest
from starlette.requests import Request

from sqlmate.execution.sandbox import SandboxResult, _build_executable_sql, _parse_single_statement
from sqlmate.settings import Settings
from sqlmate.web import app as web
from sqlmate.web.demo import demo_access, demo_reports
from sqlmate.web.demo.demo_access import DemoAccess, DemoQueryDenied
from sqlmate.web.demo.demo_identity import DemoIdentity
from sqlmate.web.demo.session_authorization import DelegatedOrderGrant, ProtectedSession, QueryPolicy
from sqlmate.web.sessions.session_graph import InvalidOption, NoPendingClarification, SessionNotFound

_A, _B = "a" * 32, "b" * 32


@pytest.fixture
def demo(tmp_path, monkeypatch):
    sessions = {}
    queries = []

    class Store:
        def __init__(self, dsn, ttl_s):
            assert dsn == "fake-session"

        @contextmanager
        def transaction(self):
            yield None

        def load(self, cursor, session_id):
            return sessions.get(session_id)

        def insert(self, cursor, session):
            assert session.session_id not in sessions
            sessions[session.session_id] = session

        def update(self, cursor, session):
            assert session.session_id in sessions
            sessions[session.session_id] = session

    def execute(sql, *, params, **kwargs):
        assert kwargs["dsn"] == "fake-business"
        executable = _build_executable_sql(_parse_single_statement(sql), 10)
        queries.append((executable, params))
        return SandboxResult(ok=True)

    monkeypatch.setattr(demo_access, "PostgresDemoSessions", Store)
    monkeypatch.setattr(demo_reports, "execute_sql", execute)
    config, pool = tmp_path / "bindings.json", tmp_path / "pool.json"
    pool.write_text(json.dumps({"customers": [
        {"account": "a", "customer_unique_id": _A}, {"account": "b", "customer_unique_id": _B},
    ]}))

    def publish(revoked=False):
        config.write_text(json.dumps({"schema_version": 1, "bindings": [
            {"account": "a", "customer_unique_id": _A, "enabled": not revoked, "binding_version": 2 if revoked else 1},
            {"account": "b", "customer_unique_id": _A if revoked else _B, "enabled": True,
             "binding_version": 2 if revoked else 1},
        ]}))

    publish()
    settings = Settings(
        web_d22_enabled=True, web_d22_signing_key="T" * 32, web_d22_bindings_path=config,
        web_d22_customer_pool_path=pool, session_dsn="fake-session", sqlmate_dsn="fake-business",
    )
    identity = DemoIdentity(key=b"T" * 32, bindings_path=config, customer_pool_path=pool)
    return settings, identity, publish, queries


def test_web_demo_ask_and_resume_bind_scope_and_current_session(demo, monkeypatch):
    settings, identity, _, queries = demo
    a, b = identity.issue("a"), identity.issue("b")
    monkeypatch.setattr(web, "settings", settings)
    monkeypatch.setattr(web, "prune_sessions_if_due", lambda _: 0)
    monkeypatch.setattr(web, "_check_rate", lambda *_: None)
    monkeypatch.setattr(web, "StreamingResponse", lambda events, **kwargs: "".join(events))

    def model_not_allowed(*args, **kwargs):
        pytest.fail("模型路径不得用于 D22 模板")

    monkeypatch.setattr(web, "_budget_exhausted", model_not_allowed)
    monkeypatch.setattr(web, "run_question", model_not_allowed)
    monkeypatch.setattr(web, "resume_question", model_not_allowed)

    def request(token: str | None, *, duplicate: bool = False):
        headers = [(b"x-user", b"a")]
        if token:
            headers.append((b"authorization", f"Bearer {token}".encode()))
        if duplicate:
            headers.append((b"authorization", f"Bearer {a}".encode()))
        return Request({"type": "http", "headers": headers})

    ask = web.AskRequest(question="本人订单")
    assert "demo_query_denied" in web.ask(request(None), ask)
    assert "demo_query_denied" in web.ask(request(a, duplicate=True), ask)
    assert "demo_query_denied" in web.ask(request(a), ask.model_copy(update={"customer_unique_id": _B}))
    assert "demo_query_denied" in web.ask(request(a), web.AskRequest(question="全平台金额汇总"))
    text = web.ask(request(a), ask)
    first = json.loads(text.splitlines()[1].removeprefix("data: "))
    assert "event: clarification" in text
    answer = web.AnswerRequest(session_id=first["session_id"], interaction_id=first["interaction_id"],
                               slot="time_range", option_id="all")
    assert "session_not_found" in web.answer(request(b), answer)
    assert "no_pending_clarification" in web.answer(request(a), answer.model_copy(update={"interaction_id": "stale"}))
    assert not queries
    assert "event: result" in web.answer(request(a), answer)
    assert "no_pending_clarification" in web.answer(request(a), answer)
    assert len(queries) == 1
    sql, params = queries[0]
    assert "customer.customer_unique_id = %(owner_id)s" in sql and _A not in sql
    assert params == {"owner_id": _A, "rolling": False}


def test_demo_revocation_and_report_scope_revalidation(demo):
    settings, identity, publish, queries = demo
    token = identity.issue("a")
    first = DemoAccess(settings).begin_query(token, "本人订单", None, None)
    publish(revoked=True)
    another = DemoAccess(settings)
    with pytest.raises(SessionNotFound):
        another.resume_clarification(token, first.session_id, first.interaction_id, "time_range", "all")
    with pytest.raises(SessionNotFound):
        another.resume_clarification(identity.issue("b"), first.session_id, first.interaction_id, "time_range", "all")
    with pytest.raises(DemoQueryDenied):
        another.begin_query(token, "本人订单", None, None)
    assert not queries
    fallback = another.begin_query(token, "近一月热销商品", None, None)
    assert fallback.execution is not None and fallback.execution.ok
    sql, params = queries[0]
    assert params is None and "customer" not in sql and "payment" not in sql


def test_demo_uses_independent_sensitive_grant_at_both_gates(demo, monkeypatch):
    settings, identity, _, queries = demo
    token = identity.issue("a")
    report = replace(demo_reports._REPORTS["own_orders"], policy=QueryPolicy("customer", True))
    monkeypatch.setitem(demo_reports._REPORTS, "own_orders", report)
    locked = DemoAccess(settings)
    with pytest.raises(DemoQueryDenied):
        locked.begin_query(token, "本人订单", None, None)
    granted = DemoAccess(settings, sensitive_access=lambda credential, report: credential == token)
    first = granted.begin_query(token, "本人订单", None, None)
    answer = (first.session_id, first.interaction_id, "time_range", "rolling_30d")
    with pytest.raises(SessionNotFound):
        locked.resume_clarification(token, *answer)
    assert not queries
    assert granted.resume_clarification(token, *answer).execution.ok
    with pytest.raises(NoPendingClarification):
        granted.resume_clarification(token, *answer)
    assert queries[0][1] == {"owner_id": _A, "rolling": True}


def test_demo_memory_defaults_sorting_and_delete_across_sessions(demo, monkeypatch):
    settings, identity, _, queries = demo
    settings = settings.model_copy(update={"web_d22_memory_enabled": True})
    a, b = identity.issue("a"), identity.issue("b")
    saved = {(_A, "a", 1): {"time_range": "rolling_30d"}}
    reads = []

    def view(self, owner):
        reads.append(owner)
        return saved.get(owner, {})

    def delete(self, owner, key):
        saved[owner].pop(key, None)

    monkeypatch.setattr(demo_access.PostgresPreferenceStore, "view", view)
    monkeypatch.setattr(demo_access.PostgresPreferenceStore, "delete", delete)
    default_question = "本人订单（可用默认时间范围）"

    first = DemoAccess(settings).begin_query(a, "本人订单", None, None)
    assert [option["id"] for option in first.pending.options] == ["rolling_30d", "all"]
    assert first.pending.default_option_id == "all"
    assert first.memory_decision.status == "ranked" and first.suggested_candidate_ref == 2
    assert not queries

    access = DemoAccess(settings)
    answered = access.resume_clarification(a, first.session_id, first.interaction_id, "time_range", "all")
    assert answered.execution.ok and answered.candidate_ref == 1
    decision = first.memory_decision.after_clarification(first.suggested_candidate_ref, answered.candidate_ref)
    assert decision.status == "overridden" and decision.hit is True
    assert queries[-1][1] == {"owner_id": _A, "rolling": False}
    assert access.begin_query(a, "本人订单（全部订单）", None, None).execution.ok
    assert queries[-1][1] == {"owner_id": _A, "rolling": False}
    defaulted = access.begin_query(a, default_question, None, None)
    assert defaulted.execution.ok and defaulted.pending is None
    assert defaulted.memory_decision.status == "adopted" and defaulted.candidate_ref == 2
    assert queries[-1][1] == {"owner_id": _A, "rolling": True}
    assert access.begin_query(b, default_question, None, None).pending is not None
    assert reads == [(_A, "a", 1), (_A, "a", 1), (_B, "b", 1)]

    assert access.delete_preference(a, "time_range")
    for session_id in (defaulted.session_id, None):
        fallback = DemoAccess(settings).begin_query(a, default_question, session_id, None)
        assert fallback.execution is None
        assert [option["id"] for option in fallback.pending.options] == ["all", "rolling_30d"]
    assert len(queries) == 3


@pytest.mark.parametrize("state", ["disabled", "missing", "unknown", "inapplicable", "unavailable", "timeout"])
def test_demo_memory_fallback_preserves_authorization_and_clarification(demo, monkeypatch, state):
    settings, identity, _, queries = demo
    settings = settings.model_copy(update={"web_d22_memory_enabled": state != "disabled"})
    a = identity.issue("a")
    reads = []

    def view(self, owner):
        reads.append(owner)
        if state == "unavailable":
            raise psycopg.OperationalError("session preference read failed")
        if state == "timeout":
            raise psycopg.errors.QueryCanceled("session preference statement timed out")
        return {
            "disabled": {"time_range": "rolling_30d"},
            "missing": {},
            "unknown": {"time_range": "legacy", "preferred_customer": _B},
            "inapplicable": {"time_range": "calendar_month", "preferred_customer": _A},
        }[state]

    monkeypatch.setattr(demo_access.PostgresPreferenceStore, "view", view)
    access = DemoAccess(settings)
    assert access.begin_query(a, "近一月热销商品", None, None).execution.ok
    assert queries[-1][1] is None
    with pytest.raises(DemoQueryDenied):
        access.begin_query(a, "本人订单（可用默认时间范围）", None, _B)
    assert reads == []

    pending = access.begin_query(a, "本人订单（可用默认时间范围）", None, None)
    assert [option["id"] for option in pending.pending.options] == ["all", "rolling_30d"]
    assert pending.memory_decision.reason == {
        "disabled": "disabled",
        "missing": "missing",
        "unknown": "invalid_value",
        "inapplicable": "option_unavailable",
        "unavailable": "read_error",
        "timeout": "read_error",
    }[state]
    assert reads == ([] if state == "disabled" else [(_A, "a", 1)])
    assert access.resume_clarification(a, pending.session_id, pending.interaction_id, "time_range", "all").execution.ok
    assert queries[-1][1] == {"owner_id": _A, "rolling": False}


@pytest.fixture
def delegated_demo(demo, monkeypatch):
    settings, identity, _, queries = demo
    settings = settings.model_copy(update={"web_d22_memory_enabled": True})
    grant = DelegatedOrderGrant(ProtectedSession("a", _A, 1, QueryPolicy("customer", False)), _B)
    saved = {}
    reads = []
    failures = []

    def view(self, owner):
        reads.append(owner)
        if failures:
            raise psycopg.errors.QueryCanceled("synthetic timeout")
        return saved.get(owner, {}).copy()

    def confirm(self, owner, key, value, confirmation_id, revision):
        assert revision == 0
        saved.setdefault(owner, {})[key] = value
        return True

    def delete(self, owner, key):
        saved[owner].pop(key)

    monkeypatch.setattr(demo_access.PostgresPreferenceStore, "view", view)
    monkeypatch.setattr(demo_access.PostgresPreferenceStore, "confirm", confirm)
    monkeypatch.setattr(demo_access.PostgresPreferenceStore, "delete", delete)
    monkeypatch.setattr(demo_access.PostgresPreferenceStore, "revision", lambda *args: 0)
    access = DemoAccess(settings, delegated_orders=grant)
    token = identity.issue("a")
    first = access.begin_query(token, "隔离验收客户订单", None, None)
    confirm_id = access.propose_preference(token, first.session_id, first.interaction_id, "preferred_customer", _B)
    assert confirm_id and access.confirm_preference(token, first.session_id, confirm_id)
    assert saved == {(_A, "a", 1): {"preferred_customer": _B}}
    reads.clear()
    return settings, identity, token, grant, queries, reads, failures


def test_delegated_memory_defaults_ranks_and_honors_explicit_choice(delegated_demo):
    settings, _, token, grant, queries, reads, _ = delegated_demo
    access = DemoAccess(settings, delegated_orders=grant)
    adopted = access.begin_query(token, "隔离验收客户订单（允许默认客户）", None, None)
    assert adopted.pending is None and adopted.execution.ok
    assert adopted.memory_decision.status == "adopted" and adopted.candidate_ref == 2
    assert queries[-1][1] == {"owner_id": _B, "rolling": False}

    ranked = access.begin_query(token, "隔离验收客户订单", None, None)
    assert ranked.memory_decision.status == "ranked" and ranked.suggested_candidate_ref == 2
    assert [option["id"] for option in ranked.pending.options] == ["secondary", "primary"]
    assert ranked.pending.default_option_id == "primary"
    answered = access.resume_clarification(token, ranked.session_id, ranked.interaction_id, "customer", "primary")
    decision = ranked.memory_decision.after_clarification(ranked.suggested_candidate_ref, answered.candidate_ref)
    assert decision.status == "overridden" and answered.candidate_ref == 1
    assert queries[-1][1] == {"owner_id": _A, "rolling": False}

    explicit = access.begin_query(token, "隔离验收客户订单（客户 A）", None, None)
    assert explicit.memory_decision.reason == "explicit_option" and explicit.candidate_ref == 1
    assert queries[-1][1] == {"owner_id": _A, "rolling": False}
    assert reads == [(_A, "a", 1)] * 2
    assert all(_A not in sql and _B not in sql for sql, _ in queries)


@pytest.mark.parametrize(("condition", "reason", "options"), [
    ("revoked", "invalid_value", ["primary"]),
    ("deleted", "missing", ["primary", "secondary"]),
    ("read_error", "read_error", ["primary", "secondary"]),
    ("disabled", "disabled", ["primary", "secondary"]),
])
def test_delegated_memory_fallback(delegated_demo, condition, reason, options):
    settings, _, token, grant, queries, reads, failures = delegated_demo
    first_access = DemoAccess(settings, delegated_orders=grant)
    offered = first_access.begin_query(token, "隔离验收客户订单", None, None)
    if condition == "revoked":
        pending_confirmation = first_access.propose_preference(
            token, offered.session_id, offered.interaction_id, "preferred_customer", _B,
        )
        assert pending_confirmation
        grant = replace(grant, secondary_customer_id=None)
    elif condition == "deleted":
        assert first_access.delete_preference(token, "preferred_customer")
    elif condition == "read_error":
        failures.append(True)
    else:
        settings = settings.model_copy(update={"web_d22_memory_enabled": False})
    access = DemoAccess(settings, delegated_orders=grant)
    open_sessions = (None, offered.session_id) if condition == "deleted" else (None,)
    for session_id in open_sessions:
        fallback = access.begin_query(token, "隔离验收客户订单（允许默认客户）", session_id, None)
        assert fallback.execution is None and fallback.memory_decision.reason == reason
        assert [option["id"] for option in fallback.pending.options] == options
    assert reads == [(_A, "a", 1)] * (1 if condition == "disabled" else 1 + len(open_sessions))
    assert not queries

    if condition == "revoked":
        assert not access.confirm_preference(token, offered.session_id, pending_confirmation)
        with pytest.raises(InvalidOption):
            access.resume_clarification(token, offered.session_id, offered.interaction_id, "customer", "secondary")
        with pytest.raises(DemoQueryDenied):
            access.begin_query(token, "隔离验收客户订单（客户 B）", None, None)
        assert access.propose_preference(token, fallback.session_id, fallback.interaction_id, "preferred_customer", _B) is None
        assert not queries
        # A restored grant cannot expand an already-issued primary-only clarification.
        with pytest.raises(InvalidOption):
            first_access.resume_clarification(token, fallback.session_id, fallback.interaction_id, "customer", "secondary")
    answer = access.resume_clarification(token, fallback.session_id, fallback.interaction_id, "customer", "primary")
    assert answer.execution.ok and queries[-1][1] == {"owner_id": _A, "rolling": False}


def test_delegated_template_requires_trusted_grant_and_global_skips_memory(delegated_demo):
    settings, identity, token, grant, queries, reads, failures = delegated_demo
    failures.append(True)
    access = DemoAccess(settings, delegated_orders=grant)
    with pytest.raises(DemoQueryDenied):
        DemoAccess(settings).begin_query(token, "隔离验收客户订单（客户 B）", None, None)
    with pytest.raises(DemoQueryDenied):
        access.begin_query(identity.issue("b"), "隔离验收客户订单（客户 B）", None, None)
    with pytest.raises(DemoQueryDenied):
        access.begin_query(token, "隔离验收客户订单", None, _B)
    public = access.begin_query(token, "近一月热销商品", None, None)
    assert public.execution.ok and public.memory_decision.reason == "scope_ineligible"
    assert len(queries) == 1 and queries[0][1] is None and not reads
