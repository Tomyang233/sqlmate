from __future__ import annotations

import importlib
from pathlib import Path
from unittest.mock import Mock

import psycopg
import pytest


@pytest.fixture
def verifier(monkeypatch):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "db/migration-test"))
    return importlib.import_module("verify_web")


def test_admin_connection_retries_when_postgres_is_starting(verifier, monkeypatch):
    connection = object()
    connect = Mock(side_effect=[psycopg.OperationalError("connection refused"), connection])
    sleeper = Mock()
    monkeypatch.setattr(verifier.psycopg, "connect", connect)
    monkeypatch.setattr(verifier, "sleep", sleeper)

    assert verifier._connect_admin("isolated-dsn") is connection
    assert connect.call_count == 2
    connect.assert_called_with("isolated-dsn", autocommit=True)
    sleeper.assert_called_once_with(1.0)


def test_admin_authentication_failure_is_immediate_and_redacted(verifier, monkeypatch):
    connect = Mock(side_effect=psycopg.OperationalError("password authentication failed: private-detail"))
    sleeper = Mock()
    monkeypatch.setattr(verifier.psycopg, "connect", connect)
    monkeypatch.setattr(verifier, "sleep", sleeper)

    with pytest.raises(verifier.VerificationError, match="连接隔离库管理员.*初始化口令") as raised:
        verifier._connect_admin("isolated-dsn")
    assert "private-detail" not in str(raised.value)
    assert "isolated-dsn" not in str(raised.value)
    connect.assert_called_once()
    sleeper.assert_not_called()


def test_admin_startup_retry_has_a_deadline(verifier, monkeypatch):
    connect = Mock(side_effect=psycopg.OperationalError("connection refused: private-detail"))
    clock = Mock(side_effect=[100.0, 124.0, 125.0])
    sleeper = Mock()
    monkeypatch.setattr(verifier.psycopg, "connect", connect)
    monkeypatch.setattr(verifier, "monotonic", clock)
    monkeypatch.setattr(verifier, "sleep", sleeper)

    with pytest.raises(verifier.VerificationError, match="TCP 连接仍不可用") as raised:
        verifier._connect_admin("isolated-dsn")
    assert "private-detail" not in str(raised.value)
    assert connect.call_count == 2
    sleeper.assert_called_once_with(1.0)


def test_database_failure_reports_stage_and_sqlstate_without_server_message(verifier):
    with pytest.raises(verifier.VerificationError, match="角色检查.*SQLSTATE 42501") as raised:
        with verifier._database_stage("角色检查"):
            raise psycopg.errors.InsufficientPrivilege("private-detail")
    assert "private-detail" not in str(raised.value)
