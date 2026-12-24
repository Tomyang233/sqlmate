"""数据库初始化脚本的账号边界（阶段 7.1）。

只读账号不得获得写权限或失去超时；会话可写账号只能碰状态表。
这两条是「SQL 只经沙箱」与「状态库不复用只读账号」的落地点，
改脚本时测试会先失败，避免权限悄悄放宽。
"""

from __future__ import annotations

import re
from pathlib import Path

INIT_DIR = Path(__file__).resolve().parents[2] / "db" / "init"


def _read(name: str) -> str:
    return (INIT_DIR / name).read_text(encoding="utf-8")


def _grants(sql: str, role: str) -> list[str]:
    """取出授予 role 的 GRANT 语句（大写化，便于断言）。"""
    pattern = re.compile(
        rf"GRANT\s+[^;]+?\s+TO\s+{role}\b[^;]*;",
        re.IGNORECASE | re.DOTALL,
    )
    return [match.group(0).upper() for match in pattern.finditer(sql)]


def test_readonly_role_keeps_read_only_and_timeout() -> None:
    sql = _read("04_roles.sql")

    assert "CREATE ROLE olist_ro" in sql
    assert "default_transaction_read_only = on" in sql
    assert "statement_timeout" in sql

    grants = _grants(sql, "olist_ro")
    assert any("SELECT" in grant for grant in grants)
    for forbidden in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
        assert all(forbidden not in grant for grant in grants), forbidden


def test_state_role_only_touches_state_table() -> None:
    sql = _read("05_rate_limit.sql") + "\n" + _read("06_web_metrics.sql")

    assert "CREATE ROLE olist_state" in sql
    assert "rate_counters" in sql
    assert "web_request_metrics" in sql

    grants = _grants(sql, "olist_state")
    assert grants, "olist_state 至少要有 rate_counters 的读写授权"
    table_grants = [
        grant
        for grant in grants
        if " ON DATABASE " not in grant and " ON SCHEMA " not in grant
    ]
    assert table_grants, "olist_state 应至少有一条表级授权"
    allowed = ("RATE_COUNTERS", "WEB_REQUEST_METRICS", "WEB_LLM_USAGE")
    relation_grants = [grant for grant in table_grants if " ON SEQUENCE " not in grant]
    sequence_grants = [grant for grant in table_grants if " ON SEQUENCE " in grant]
    assert all(any(table in grant for table in allowed) for grant in relation_grants), grants
    # 序列只给 USAGE / SELECT，用于指标表自增主键写入
    assert all("WEB_" in grant for grant in sequence_grants), sequence_grants
    # 会话可写账号不得拿到业务表的 SELECT
    assert all("ALL TABLES" not in grant for grant in grants), grants
    # 指标表只追加，不授予 UPDATE / DELETE
    metric_grants = [grant for grant in relation_grants if "WEB_" in grant]
    assert metric_grants, grants
    for grant in metric_grants:
        assert "UPDATE" not in grant, grant
        assert "DELETE" not in grant, grant


def test_session_role_only_touches_session_schema() -> None:
    sql = _read("07_session_state.sql")

    assert "CREATE ROLE olist_session" in sql
    assert "CREATE SCHEMA IF NOT EXISTS session_state" in sql

    grants = _grants(sql, "olist_session")
    assert grants, "olist_session 至少要有会话表的读写授权"
    # 只允许 session_state schema 与其下会话表，不得碰 public / 业务表
    assert all("SESSION_STATE" in grant or " ON DATABASE " in grant for grant in grants), grants
    assert any("SELECT" in grant and "INSERT" in grant for grant in grants), grants
    assert all("PUBLIC" not in grant for grant in grants), grants

    # 会话表落在独立 schema，运行账号与业务库 public 表隔离
    for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations"):
        assert f"session_state.{table}" in sql, table


def test_init_scripts_only_carry_placeholders() -> None:
    for name in ("04_roles.sql", "05_rate_limit.sql", "07_session_state.sql"):
        sql = _read(name)
        passwords = re.findall(r"PASSWORD\s+'([^']*)'", sql, re.IGNORECASE)
        assert passwords, f"{name} 应显式声明占位密码"
        assert all(pw.startswith("CHANGE_ME") for pw in passwords), passwords


def test_preference_migration_grants_only_required_session_table_access() -> None:
    assert "ALL TABLES" not in _read("07_session_state.sql").upper()
    sql = _read("09_session_preferences.sql")
    assert _grants(sql, "olist_session") == [
        "GRANT SELECT, INSERT, UPDATE ON TABLE SESSION_STATE.MEMORY_PREFERENCES TO OLIST_SESSION;"
    ]
    for role in ("olist_ro", "olist_state", "PUBLIC"):
        assert not _grants(sql, role)


def test_demo_session_migration_grants_only_session_account_access() -> None:
    sql = _read("10_demo_sessions.sql")
    assert _grants(sql, "olist_session") == [
        "GRANT SELECT, INSERT, UPDATE, DELETE ON SESSION_STATE.DEMO_SESSIONS TO OLIST_SESSION;"
    ]
    for role in ("olist_ro", "olist_state", "PUBLIC"):
        assert not _grants(sql, role)
