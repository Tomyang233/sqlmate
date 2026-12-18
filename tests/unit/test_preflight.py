"""交付前自检脚本：分支覆盖、回滚与凭据不外泄。"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from scripts import preflight
from scripts.preflight import (
    Check,
    check_compose,
    check_env_file,
    check_rate_store,
    check_sandbox,
    check_session,
    exit_code,
    render,
    run_checks,
)
from sqlmate.settings import Settings


@dataclass
class FakeCursor:
    conn: "FakeConn"

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False

    def execute(self, sql: str, params: Any = ()) -> None:
        self.conn.executed.append((sql, params))
        self.conn.current = self.conn.rows.pop(0) if self.conn.rows else None

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.conn.current


class FakeConn:
    """按 execute 顺序逐条返回预置行；记录回滚与关闭。"""

    def __init__(self, rows: list[tuple[Any, ...] | None]) -> None:
        self.rows = list(rows)
        self.current: tuple[Any, ...] | None = None
        self.executed: list[tuple[str, Any]] = []
        self.rolled_back = 0
        self.closed = False

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def rollback(self) -> None:
        self.rolled_back += 1

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> "FakeConn":
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "_env_file": None,
        "sqlmate_dsn": "postgresql://olist_ro:CHANGE_ME@127.0.0.1:5432/olist",
        "web_state_dsn": None,
        "session_dsn": None,
        "llm_model": "",
        "llm_api_key": "",
    }
    values.update(overrides)
    return Settings(**values)


def test_env_file_missing_and_present(tmp_path: Path) -> None:
    missing = tmp_path / "absent.env"
    assert check_env_file(missing).status == "fail"

    present = tmp_path / ".env"
    present.write_text("PLACEHOLDER=1\n", encoding="utf-8")
    result = check_env_file(present)
    assert result.status == "ok"
    assert "PLACEHOLDER" not in result.detail


def test_compose_skip_and_failure() -> None:
    assert check_compose(skip=True).status == "skip"

    def missing_docker() -> Any:
        raise FileNotFoundError("docker")

    assert check_compose(runner=missing_docker).status == "skip"

    def broken() -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(["docker"], 1, "", "yaml: line 3: mapping values are not allowed")

    result = check_compose(runner=broken)
    assert result.status == "fail"
    assert "yaml: line 3" in result.detail


def test_sandbox_ok_warns_on_write_privilege_and_missing_table() -> None:
    ok = check_sandbox("dsn", connect=lambda dsn: FakeConn([("olist_ro", True), (False,)]))
    assert ok.status == "ok"
    assert "olist_ro" in ok.detail

    writable = check_sandbox("dsn", connect=lambda dsn: FakeConn([("olist_ro", True), (True,)]))
    assert writable.status == "warn"

    no_table = check_sandbox("dsn", connect=lambda dsn: FakeConn([("olist_ro", False)]))
    assert no_table.status == "fail"
    assert "db/init" in no_table.detail


def test_connect_error_does_not_leak_credentials() -> None:
    def explode(_dsn: str) -> Any:
        raise RuntimeError(
            "connection failed: postgresql://olist_ro:sup3r-secret@127.0.0.1:5432/olist"
        )

    result = check_sandbox("dsn", connect=explode)
    assert result.status == "fail"
    assert "sup3r-secret" not in result.detail
    assert "://***@" in result.detail


def test_session_requires_search_path_tables_and_version() -> None:
    ok = check_session(
        "dsn",
        connect=lambda dsn: FakeConn(
            [("olist_session", "session_state, public"), (True, True), (9,), (True,), (False,)]
        ),
    )
    assert ok.status == "ok"
    assert "9" in ok.detail

    wrong_version = check_session(
        "dsn",
        connect=lambda dsn: FakeConn(
            [("olist_session", "session_state"), (True, True), (7,), (True,), (False,)]
        ),
    )
    assert wrong_version.status == "fail"
    assert "7" in wrong_version.detail

    no_search_path = check_session(
        "dsn", connect=lambda dsn: FakeConn([("olist_session", "public")])
    )
    assert no_search_path.status == "fail"
    assert "search_path" in no_search_path.detail

    no_tables = check_session(
        "dsn", connect=lambda dsn: FakeConn([("olist_session", "session_state"), (False, False)])
    )
    assert no_tables.status == "fail"
    assert "07_session_state.sql" in no_tables.detail

    over_reach = check_session(
        "dsn",
        connect=lambda dsn: FakeConn(
            [("olist_session", "session_state"), (True, True), (9,), (True,), (True,)]
        ),
    )
    assert over_reach.status == "warn"


def test_rate_store_checks_increment_and_rolls_back() -> None:
    ok_conn = FakeConn([("olist_state",), (True,), (1,), (2,)])
    result = check_rate_store("dsn", connect=lambda dsn: ok_conn)
    assert result.status == "ok"
    assert ok_conn.rolled_back == 1
    assert ok_conn.closed is True

    stuck_conn = FakeConn([("olist_state",), (True,), (5,), (5,)])
    stuck = check_rate_store("dsn", connect=lambda dsn: stuck_conn)
    assert stuck.status == "fail"
    assert stuck_conn.rolled_back == 1

    missing = check_rate_store("dsn", connect=lambda dsn: FakeConn([("olist_state",), (False,)]))
    assert missing.status == "fail"
    assert "05_rate_limit.sql" in missing.detail


def test_run_checks_warns_on_missing_optional_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preflight, "check_env_file", lambda: Check("env", "ok", "测试桩"))
    monkeypatch.setattr(
        preflight, "_connect", lambda dsn: FakeConn([("olist_ro", True), (False,)])
    )

    checks = run_checks(_settings(), skip_docker=True)
    by_name = {item.name: item for item in checks}

    assert by_name["sandbox"].status == "ok"
    assert by_name["rate_store"].status == "warn"
    assert by_name["session"].status == "warn"
    assert by_name["llm"].status == "warn"
    assert exit_code(checks) == 0

    text = render(checks)
    assert "合计" in text
    assert "fail 0" in text


def test_exit_code_fails_on_any_fail() -> None:
    checks = [Check("env", "ok", ""), Check("sandbox", "fail", "连接失败")]
    assert exit_code(checks) == 1
    assert "[fail]" in render(checks)
