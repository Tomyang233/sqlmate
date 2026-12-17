"""阶段 7.0：限流 / 预算存储的 InMemory 实现与工厂分支。"""

from __future__ import annotations

import pytest

from sqlmate.settings import Settings
from sqlmate.web import security as security_module
from sqlmate.web.security import (
    InMemoryRateLimitStore,
    PostgresRateLimitStore,
    budget_day_key,
    build_rate_limit_store,
    client_ip,
    rate_limit_key,
)


class _FakeRequest:
    def __init__(self, headers: dict[str, str] | None = None, host: str | None = "127.0.0.1"):
        self.headers = headers or {}

        class _Client:
            def __init__(self, h: str | None):
                self.host = h

        self.client = _Client(host) if host else None


def test_rate_limit_allows_within_window_and_blocks_beyond():
    store = InMemoryRateLimitStore()
    for i in range(3):
        result = store.check_rate("k", limit=3, window_s=60)
        assert result.allowed is True
        assert result.remaining == 3 - (i + 1)
        assert result.retry_after_s is None
    blocked = store.check_rate("k", limit=3, window_s=60)
    assert blocked.allowed is False
    assert blocked.remaining == 0
    assert blocked.retry_after_s is not None and blocked.retry_after_s > 0


def test_rate_limit_keys_are_independent():
    store = InMemoryRateLimitStore()
    store.check_rate("a", limit=1, window_s=60)
    assert store.check_rate("a", limit=1, window_s=60).allowed is False
    assert store.check_rate("b", limit=1, window_s=60).allowed is True


def test_budget_check_then_consume_then_exhaust():
    store = InMemoryRateLimitStore()
    day_key = budget_day_key("1.2.3.4")
    initial = store.check_budget(day_key, limit=100)
    assert initial.allowed is True and initial.used == 0 and initial.limit == 100
    assert store.consume_budget(day_key, 40, ttl_s=60) == 40
    after = store.check_budget(day_key, limit=100)
    assert after.used == 40 and after.allowed is True
    assert store.consume_budget(day_key, 60, ttl_s=60) == 100
    exhausted = store.check_budget(day_key, limit=100)
    assert exhausted.allowed is False and exhausted.used == 100


def test_expired_counter_is_swept():
    store = InMemoryRateLimitStore()
    # 直接塞入一个已过期的计数（expires_at 为过去）。
    store._counters["budget:1.2.3.4:2000-01-01"] = (999, 0.0)  # noqa: SLF001
    result = store.check_budget("budget:1.2.3.4:2000-01-01", limit=10)
    assert result.used == 0 and result.allowed is True


def test_build_store_auto_falls_back_to_memory_without_dsn():
    settings = Settings(web_rate_limit_backend="auto", web_state_dsn=None)
    store = build_rate_limit_store(settings)
    assert isinstance(store, InMemoryRateLimitStore)


def test_build_store_memory_forces_memory_even_with_dsn():
    settings = Settings(web_rate_limit_backend="memory", web_state_dsn="postgres://x")
    store = build_rate_limit_store(settings)
    assert isinstance(store, InMemoryRateLimitStore)


def test_build_store_postgres_requires_dsn():
    settings = Settings(web_rate_limit_backend="postgres", web_state_dsn=None)
    with pytest.raises(ValueError):
        build_rate_limit_store(settings)


def test_build_store_postgres_selects_pg_when_dsn_present():
    settings = Settings(web_rate_limit_backend="postgres", web_state_dsn="postgres://u:p@h/db")
    store = build_rate_limit_store(settings)
    assert isinstance(store, PostgresRateLimitStore)


def test_build_store_auto_selects_pg_when_dsn_present():
    settings = Settings(web_rate_limit_backend="auto", web_state_dsn="postgres://u:p@h/db")
    store = build_rate_limit_store(settings)
    assert isinstance(store, PostgresRateLimitStore)


def test_client_ip_uses_direct_host_by_default():
    assert client_ip(_FakeRequest(host="9.9.9.9"), trust_proxy=False) == "9.9.9.9"


def test_client_ip_trusts_forwarded_for():
    req = _FakeRequest(headers={"x-forwarded-for": "1.1.1.1, 2.2.2.2"}, host="9.9.9.9")
    assert client_ip(req, trust_proxy=True) == "1.1.1.1"


def test_client_ip_falls_back_when_no_forwarded_header():
    req = _FakeRequest(headers={}, host="9.9.9.9")
    assert client_ip(req, trust_proxy=True) == "9.9.9.9"


def test_rate_limit_key_includes_window_and_budget_key_includes_date():
    key = rate_limit_key("1.1.1.1", "sess-1")
    assert key.startswith("rl:1.1.1.1:sess-1:")
    day = budget_day_key("1.1.1.1")
    assert day.startswith("budget:1.1.1.1:")
    # 同一天同 IP 的键稳定
    assert budget_day_key("1.1.1.1") == day
