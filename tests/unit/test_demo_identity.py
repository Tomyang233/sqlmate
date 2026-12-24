from __future__ import annotations

import json
from pathlib import Path

import pytest

from sqlmate.web.demo import demo_identity
from sqlmate.web.demo.demo_identity import DemoIdentity, load_demo_bindings

_KEY = b"A" * 32
_CUSTOMER_A = "a" * 32
_CUSTOMER_B = "b" * 32
_CUSTOMER_C = "c" * 32
_ROOT = Path(__file__).resolve().parents[2]


def _row(account, customer, *, version=1, enabled=True):
    return dict(
        account=account,
        customer_unique_id=customer,
        binding_version=version,
        enabled=enabled,
    )


def _write_bindings(path, *rows, schema_version=1):
    payload = {"schema_version": schema_version, "bindings": rows}
    staging = path.with_suffix(".new")
    staging.write_text(json.dumps(payload), encoding="utf-8")
    staging.replace(path)


@pytest.fixture
def demo(tmp_path, monkeypatch):
    monkeypatch.setattr(demo_identity, "time", lambda: 1000)
    path = tmp_path / "bindings.json"
    pool_path = tmp_path / "pool.json"
    pool = {
        "customers": [
            {"account": "demo_a", "customer_unique_id": _CUSTOMER_A},
            {"account": "demo_b", "customer_unique_id": _CUSTOMER_B},
            {"account": "demo_c", "customer_unique_id": _CUSTOMER_C},
        ]
    }
    pool_path.write_text(json.dumps(pool), encoding="utf-8")
    _write_bindings(path, _row("demo_a", _CUSTOMER_A), _row("demo_b", _CUSTOMER_B))
    service = DemoIdentity(key=_KEY, bindings_path=path, customer_pool_path=pool_path)
    return service, path, pool_path


def test_repository_config_uses_the_demo_customer_pool():
    pool_path = _ROOT / "data/eval/demo_customers.json"
    path = _ROOT / "deploy/demo_customer_bindings.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    bindings = load_demo_bindings(path, pool_path)
    assert {account: binding.owner_id for account, binding in bindings.items()} == {
        row["account"]: row["customer_unique_id"] for row in config["bindings"] if row["enabled"]
    }


def test_signed_assertions_resolve_distinct_owners(demo):
    service, _, _ = demo
    for account, customer in [("demo_a", _CUSTOMER_A), ("demo_b", _CUSTOMER_B)]:
        token = service.issue(account)
        binding = service.verify(token)
        assert binding is not None
        assert (binding.account, binding.owner_id, binding.binding_version) == (account, customer, 1)
        assert customer not in token


@pytest.mark.parametrize("token", [None, "", "demo_a", "a" * 257, "合成账号", b"demo_a"])
def test_rejects_missing_or_malformed_credentials(demo, token):
    service, _, _ = demo
    assert service.verify(token) is None


def test_rejects_changed_subject_and_wrong_signing_key(demo):
    service, path, pool_path = demo
    token = service.issue("demo_a")
    assert service.verify(token.replace(".demo_a.", ".demo_b.")) is None

    other = DemoIdentity(key=b"B" * 32, bindings_path=path, customer_pool_path=pool_path)
    assert service.verify(other.issue("demo_a")) is None


@pytest.mark.parametrize(("age", "valid"), [(-1, False), (0, True), (899, True), (900, False)])
def test_verifies_the_credential_lifetime(demo, monkeypatch, age, valid):
    service, _, _ = demo
    token = service.issue("demo_a")
    monkeypatch.setattr(demo_identity, "time", lambda: 1000 + age)
    assert (service.verify(token) is not None) is valid


def test_revocation_and_reactivation_require_a_new_credential(demo):
    service, path, _ = demo
    old = service.issue("demo_a")
    unaffected = service.issue("demo_b")
    _write_bindings(
        path,
        _row("demo_a", _CUSTOMER_A, version=2, enabled=False),
        _row("demo_b", _CUSTOMER_B),
    )
    assert service.verify(old) is None
    assert service.verify(unaffected) is not None
    with pytest.raises(ValueError, match="没有启用"):
        service.issue("demo_a")

    _write_bindings(path, _row("demo_a", _CUSTOMER_A, version=3), _row("demo_b", _CUSTOMER_B))
    assert service.verify(old) is None
    restored = service.verify(service.issue("demo_a"))
    assert restored is not None and restored.owner_id == _CUSTOMER_A


def test_remapping_uses_the_new_owner_even_if_version_was_not_bumped(demo):
    service, path, _ = demo
    old = service.issue("demo_a")
    _write_bindings(path, _row("demo_a", _CUSTOMER_C), _row("demo_b", _CUSTOMER_B))
    assert service.verify(old) is None
    remapped = service.verify(service.issue("demo_a"))
    assert remapped is not None and remapped.owner_id == _CUSTOMER_C


@pytest.mark.parametrize("other", [
    _row("demo_a", _CUSTOMER_B),
    _row("demo_b", _CUSTOMER_A),
    _row("unknown", _CUSTOMER_B),
    _row("demo_b", "d" * 32),
    _row("demo_b", _CUSTOMER_B, version=0),
    _row("demo_b", _CUSTOMER_B, version=True),
    _row("demo_b", _CUSTOMER_B, version=2**63),
])
def test_invalid_binding_config_ends_access(demo, other):
    service, path, pool_path = demo
    token = service.issue("demo_a")
    _write_bindings(path, _row("demo_a", _CUSTOMER_A), other)
    with pytest.raises(ValueError):
        load_demo_bindings(path, pool_path)
    assert service.verify(token) is None


def test_unreadable_invalid_or_unknown_config_has_no_cached_fallback(demo):
    service, path, _ = demo
    token = service.issue("demo_a")
    _write_bindings(path, _row("demo_a", _CUSTOMER_A), schema_version=2)
    assert service.verify(token) is None
    path.write_text("{", encoding="utf-8")
    assert service.verify(token) is None
    path.unlink()
    assert service.verify(token) is None


def test_needs_an_explicit_signing_key_and_an_enabled_account(demo):
    service, path, pool_path = demo
    with pytest.raises(ValueError, match="至少 32 字节"):
        DemoIdentity(key=b"short", bindings_path=path, customer_pool_path=pool_path)
    with pytest.raises(ValueError, match="没有启用"):
        service.issue("demo_c")
