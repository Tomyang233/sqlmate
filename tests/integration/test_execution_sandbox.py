import os

import psycopg
import pytest

from sqlmate.execution.sandbox import execute_sql

# 集成测试只认显式注入的 DSN，不读 .env、不回退占位符。
DSN = os.getenv("SQLMATE_DSN")


def _db_available() -> bool:
    if not DSN:
        return False
    try:
        with psycopg.connect(DSN, connect_timeout=2):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _db_available(), reason="SQLMATE_DSN 未注入或 PostgreSQL 不可用"
)


def test_valid_select():
    r = execute_sql("SELECT count(*) AS n FROM orders")
    assert r.ok, r.error_message
    assert r.columns == ["n"]
    assert r.rows[0][0] == 99441


def test_delete_rejected():
    r = execute_sql("DELETE FROM orders")
    assert not r.ok
    assert r.error_code == "not_select"


def test_multiple_statements_rejected():
    r = execute_sql("SELECT 1; SELECT 2")
    assert not r.ok
    assert r.error_code == "multiple_statements"


def test_table_not_allowed():
    r = execute_sql("SELECT * FROM secret_table")
    assert not r.ok
    assert r.error_code == "table_not_allowed"


def test_column_not_found():
    r = execute_sql("SELECT not_a_column FROM orders")
    assert not r.ok
    assert r.error_code == "column_not_found"


def test_ambiguous_column():
    r = execute_sql(
        "SELECT customer_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id"
    )
    assert not r.ok
    assert r.error_code == "ambiguous_column"


def test_undefined_function():
    r = execute_sql("SELECT does_not_exist(1)")
    assert not r.ok
    assert r.error_code == "undefined_function"


def test_grouping_error():
    r = execute_sql("SELECT customer_city, count(*) FROM customers GROUP BY customer_state")
    assert not r.ok
    assert r.error_code == "grouping_error"


def test_syntax_error():
    r = execute_sql("SELECT FROM WHERE")
    assert not r.ok
    assert r.error_code == "syntax_error"


def test_force_limit():
    r = execute_sql("SELECT * FROM geolocation", max_rows=100)
    assert r.ok, r.error_message
    assert r.row_count == 100
    assert r.truncated is True


def test_timeout():
    r = execute_sql("SELECT pg_sleep(2)", statement_timeout_ms=200)
    assert not r.ok
    assert r.error_code == "timeout"


def test_cte_allowed():
    sql = "WITH t AS (SELECT order_id FROM orders LIMIT 3) SELECT count(*) FROM t"
    r = execute_sql(sql)
    assert r.ok, r.error_message
    assert r.rows[0][0] == 3


def test_join_and_aggregate():
    sql = """
        SELECT c.customer_state, count(*) AS n
        FROM orders o
        JOIN customers c ON c.customer_id = o.customer_id
        GROUP BY c.customer_state
        ORDER BY n DESC
        LIMIT 3
    """
    r = execute_sql(sql)
    assert r.ok, r.error_message
    assert r.columns == ["customer_state", "n"]
    assert len(r.rows) == 3
