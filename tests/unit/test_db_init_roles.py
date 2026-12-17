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
    sql = _read("05_rate_limit.sql")

    assert "CREATE ROLE olist_state" in sql
    assert "rate_counters" in sql

    grants = _grants(sql, "olist_state")
    assert grants, "olist_state 至少要有 rate_counters 的读写授权"
    table_grants = [
        grant
        for grant in grants
        if " ON DATABASE " not in grant and " ON SCHEMA " not in grant
    ]
    assert table_grants, "olist_state 应至少有一条表级授权"
    assert all("RATE_COUNTERS" in grant for grant in table_grants), table_grants
    # 会话可写账号不得拿到业务表的 SELECT
    assert all("ALL TABLES" not in grant for grant in grants), grants


def test_init_scripts_only_carry_placeholders() -> None:
    for name in ("04_roles.sql", "05_rate_limit.sql"):
        sql = _read(name)
        passwords = re.findall(r"PASSWORD\s+'([^']*)'", sql, re.IGNORECASE)
        assert passwords, f"{name} 应显式声明占位密码"
        assert all(pw.startswith("CHANGE_ME") for pw in passwords), passwords
