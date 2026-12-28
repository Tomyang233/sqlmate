"""有界连接池（阶段 7.1）：复用、上限、等待超时的结构化错误。"""

from __future__ import annotations

from unittest.mock import MagicMock

import psycopg
import pytest
from psycopg_pool import PoolTimeout

from sqlmate.execution import pool as pool_module
from sqlmate.execution import sandbox as sandbox_module
from sqlmate.settings import get_settings

DSN = "postgresql://olist_ro:CHANGE_ME@127.0.0.1:1/olist"


@pytest.fixture(autouse=True)
def _clean_pool():
    yield
    pool_module.close_pools()


def test_get_pool_reuses_same_instance_per_dsn() -> None:
    first = pool_module.get_pool(DSN)
    second = pool_module.get_pool(DSN)
    other = pool_module.get_pool(DSN + "?application_name=x")

    assert first is second
    assert other is not first


def test_pool_bounds_and_timeout_follow_settings() -> None:
    settings = get_settings()
    pool = pool_module.get_pool(DSN)

    assert pool.max_size == settings.sqlmate_pool_max_size
    assert pool.timeout == pytest.approx(settings.sqlmate_pool_acquire_timeout_s)


def test_close_pools_discards_instance() -> None:
    pool = pool_module.get_pool(DSN)
    pool_module.close_pools()

    assert pool.closed
    assert pool_module.get_pool(DSN) is not pool


class _TimedOutPool:
    """模拟池被占满：获取连接时抛 PoolTimeout。"""

    def connection(self) -> None:
        raise PoolTimeout("pool exhausted")


def test_execute_sql_maps_pool_timeout_to_connection_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sandbox_module, "get_pool", lambda dsn: _TimedOutPool())

    result = sandbox_module.execute_sql("SELECT 1", dsn=DSN)

    assert result.ok is False
    assert result.error_code == "connection_error"
    assert "连接池等待超时" in (result.error_message or "")


class _PsycopgErrorPool:
    """模拟数据库返回 SQLSTATE 错误。"""

    def connection(self, **kwargs):
        raise psycopg.errors.SyntaxError("  bad syntax  ")


def test_execute_sql_maps_psycopg_error_to_structured_result(monkeypatch):
    monkeypatch.setattr(sandbox_module, "get_pool", lambda dsn: _PsycopgErrorPool())

    result = sandbox_module.execute_sql("SELECT 1", dsn=DSN)

    assert isinstance(result, sandbox_module.SandboxResult)
    assert result.ok is False
    assert result.error_code == "syntax_error"
    assert result.error_message == "bad syntax"


def test_execute_sql_statement_timeout_uses_millisecond_scale(monkeypatch):
    """剩余 1s 预算对应 statement_timeout=1000ms，不得按 1001 缩放。"""
    pool = MagicMock()
    pool.timeout = 10
    cursor = pool.connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
    cursor.description = []
    cursor.fetchall.return_value = []
    monkeypatch.setattr(sandbox_module, "get_pool", lambda dsn: pool)
    monkeypatch.setattr(sandbox_module.time, "monotonic", lambda: 99.0)

    result = sandbox_module.execute_sql(
        "SELECT 1", dsn=DSN, deadline=100.0, statement_timeout_ms=5000,
    )

    assert result.ok is True
    assert cursor.execute.call_args_list[0].args == (
        "SELECT set_config('statement_timeout', %s, false)",
        ("1000",),
    )
