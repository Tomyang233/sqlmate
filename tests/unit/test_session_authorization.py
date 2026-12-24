from __future__ import annotations

import json

import pytest

from sqlmate.web.demo import demo_identity
from sqlmate.web.demo.demo_identity import DemoIdentity
from sqlmate.web.demo.session_authorization import QueryPolicy, SessionAuthorization

_A = "a" * 32
_B = "b" * 32
_C = "c" * 32
_CUSTOMER = QueryPolicy("customer", sensitive=False)
_GLOBAL = QueryPolicy("global", sensitive=False)


def _binding(account, customer, *, version=1, enabled=True):
    return {
        "account": account,
        "customer_unique_id": customer,
        "binding_version": version,
        "enabled": enabled,
    }


def _publish(path, *bindings):
    temporary = path.with_suffix(".new")
    temporary.write_text(json.dumps({"schema_version": 1, "bindings": bindings}), encoding="utf-8")
    temporary.replace(path)


@pytest.fixture
def demo(tmp_path, monkeypatch):
    monkeypatch.setattr(demo_identity, "time", lambda: 1000)
    config = tmp_path / "bindings.json"
    pool = tmp_path / "pool.json"
    pool.write_text(json.dumps({"customers": [
        {"account": "demo_a", "customer_unique_id": _A},
        {"account": "demo_b", "customer_unique_id": _B},
        {"account": "demo_c", "customer_unique_id": _C},
    ]}), encoding="utf-8")
    _publish(config, _binding("demo_a", _A), _binding("demo_b", _B))
    identity = DemoIdentity(key=b"A" * 32, bindings_path=config, customer_pool_path=pool)
    return SessionAuthorization(identity), identity, config


def test_owner_can_restore_customer_query_with_server_resolved_identity(demo):
    authorization, identity, _ = demo
    token = identity.issue("demo_a")
    query = authorization.authorize_query(token, _CUSTOMER)
    assert query is not None and query.protected_session is not None
    assert (query.scope, query.customer_unique_id, query.memory_owner_id) == ("customer", _A, _A)
    assert authorization.authorize_resume(token, query.protected_session) == query


def test_known_session_id_does_not_authorize_another_user(demo):
    authorization, identity, _ = demo
    query = authorization.authorize_query(identity.issue("demo_a"), _CUSTOMER)
    assert query is not None and query.protected_session is not None
    sessions = {"known-session-id": query.protected_session}
    token_b = identity.issue("demo_b")
    assert authorization.authorize_resume(token_b, sessions.get("known-session-id")) is None
    assert authorization.authorize_resume(token_b, sessions.get("absent-session-id")) is None
    assert authorization.authorize_query(token_b, _CUSTOMER, requested_customer_id=_A) is None


def test_customer_parameter_can_only_match_the_verified_binding(demo):
    authorization, identity, _ = demo
    token = identity.issue("demo_a")
    query = authorization.authorize_query(token, _CUSTOMER, requested_customer_id=_A)
    assert query is not None and query.customer_unique_id == _A
    assert authorization.authorize_query(token, _CUSTOMER, requested_customer_id=_B) is None
    assert authorization.authorize_query(token, _GLOBAL, requested_customer_id=_A) is None


@pytest.mark.parametrize("identity_state", ["missing", "invalid", "expired", "revoked", "config_missing", "conflict"])
def test_unusable_identity_blocks_resume_and_customer_query_but_allows_new_global(
    demo, monkeypatch, identity_state
):
    authorization, identity, config = demo
    token = identity.issue("demo_a")
    query = authorization.authorize_query(token, _CUSTOMER)
    assert query is not None and query.protected_session is not None
    if identity_state == "missing":
        token = None
    elif identity_state == "invalid":
        token = "demo_a"
    elif identity_state == "expired":
        monkeypatch.setattr(demo_identity, "time", lambda: 1900)
    elif identity_state == "revoked":
        _publish(config, _binding("demo_a", _A, version=2, enabled=False), _binding("demo_b", _B))
    elif identity_state == "config_missing":
        config.unlink()
    else:
        _publish(config, _binding("demo_a", _A), _binding("demo_b", _A))

    assert authorization.authorize_resume(token, query.protected_session) is None
    assert authorization.authorize_query(token, _CUSTOMER) is None
    fallback = authorization.authorize_query(token, _GLOBAL)
    assert fallback is not None and fallback.scope == "global"
    assert fallback.customer_unique_id is None
    assert fallback.memory_owner_id is None
    assert fallback.protected_session is None


def test_remap_and_customer_reassignment_do_not_transfer_the_old_session(demo):
    authorization, identity, config = demo
    _publish(config, _binding("demo_a", _A, version=2), _binding("demo_b", _B))
    token = identity.issue("demo_a")
    old = authorization.authorize_query(token, _CUSTOMER)
    assert old is not None and old.protected_session is not None

    _publish(config, _binding("demo_a", _C, version=3), _binding("demo_b", _A, version=2))
    token_a = identity.issue("demo_a")
    token_b = identity.issue("demo_b")
    assert authorization.authorize_resume(token, old.protected_session) is None
    assert authorization.authorize_resume(token_a, old.protected_session) is None
    assert authorization.authorize_resume(token_b, old.protected_session) is None
    current = authorization.authorize_query(token_a, _CUSTOMER)
    assert current is not None and current.customer_unique_id == _C


def test_reactivated_binding_does_not_reopen_previous_session(demo):
    authorization, identity, config = demo
    query = authorization.authorize_query(identity.issue("demo_a"), _CUSTOMER)
    assert query is not None and query.protected_session is not None
    _publish(config, _binding("demo_a", _A, version=2, enabled=False))
    _publish(config, _binding("demo_a", _A, version=3))
    token = identity.issue("demo_a")
    assert authorization.authorize_resume(token, query.protected_session) is None
    assert authorization.authorize_query(token, _CUSTOMER) is not None


def test_authenticated_global_query_keeps_protection_without_injecting_customer_or_memory(demo):
    authorization, identity, _ = demo
    token = identity.issue("demo_a")
    query = authorization.authorize_query(token, _GLOBAL)
    assert query is not None and query.protected_session is not None
    assert query.customer_unique_id is None and query.memory_owner_id is None
    assert authorization.authorize_resume(token, query.protected_session) == query
    assert authorization.authorize_resume(None, query.protected_session) is None


@pytest.mark.parametrize("scope", ["global", "customer"])
def test_sensitive_query_and_resume_require_independent_authorization(demo, scope):
    authorization, identity, _ = demo
    token = identity.issue("demo_a")
    policy = QueryPolicy(scope, sensitive=True)
    assert authorization.authorize_query(token, policy) is None
    query = authorization.authorize_query(token, policy, sensitive_access_granted=True)
    assert query is not None and query.protected_session is not None
    assert authorization.authorize_resume(token, query.protected_session) is None
    assert authorization.authorize_resume(token, query.protected_session, sensitive_access_granted=True) == query


def test_independent_authorization_never_supplies_a_customer_binding(demo):
    authorization, _, _ = demo
    assert authorization.authorize_query(None, QueryPolicy("customer", True), sensitive_access_granted=True) is None
    global_query = authorization.authorize_query(None, QueryPolicy("global", True), sensitive_access_granted=True)
    assert global_query is not None
    assert global_query.customer_unique_id is None and global_query.memory_owner_id is None


@pytest.mark.parametrize("policy", [None, QueryPolicy("unknown", False), QueryPolicy("global", None)])
def test_unknown_query_policy_cannot_use_the_public_fallback(demo, policy):
    authorization, identity, _ = demo
    assert authorization.authorize_query(identity.issue("demo_a"), policy, sensitive_access_granted=True) is None
