"""标签一致性检查的单元测试。

校验 `sqlmate.evaluation.dataset.label_check` 与 docs/evaluation.md 算子标签字典对齐：
- 标签描述 gold SQL，与实际能力精确匹配（不多标、不漏标）；
- date_trunc 覆盖 DATE_TRUNC / EXTRACT(<时间单位>) / TO_CHAR；
- order_limit 须 ORDER BY 与 LIMIT 同时出现；
- null_handling 不含 NULLS LAST。
"""

import json
from pathlib import Path

import pytest

from sqlmate.evaluation.dataset.dataset import validate_raw_samples
from sqlmate.evaluation.dataset.label_check import (
    check_labels,
    infer_operators,
    infer_tables,
)

GOLD_PATH = Path(__file__).resolve().parents[2] / "data" / "eval" / "gold.json"


# ---------- infer_operators：正例 ----------

@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT count(*) FROM orders", {"count"}),
        ("SELECT sum(price) FROM order_items", {"sum"}),
        ("SELECT avg(price) FROM order_items", {"avg"}),
        ("SELECT min(price) FROM order_items", {"min"}),
        ("SELECT max(price) FROM order_items", {"max"}),
        ("SELECT order_status, count(*) FROM orders GROUP BY order_status", {"count", "group_by"}),
        (
            "SELECT order_status, count(*) FROM orders GROUP BY order_status HAVING count(*) > 10",
            {"count", "group_by", "having"},
        ),
        (
            "SELECT count(*) FROM orders o JOIN customers c ON o.customer_id = c.customer_id",
            {"count", "join"},
        ),
        ("SELECT DISTINCT seller_state FROM sellers", {"distinct"}),
        (
            "SELECT CASE WHEN price > 100 THEN 'hi' ELSE 'lo' END FROM order_items",
            {"case_when"},
        ),
        (
            "SELECT count(*) FROM orders WHERE order_id IN (SELECT order_id FROM order_items)",
            {"count", "subquery"},
        ),
        (
            "SELECT * FROM orders ORDER BY order_purchase_timestamp DESC LIMIT 10",
            {"order_limit"},
        ),
        # date_trunc 的三种等价写法
        (
            "SELECT date_trunc('month', order_purchase_timestamp) FROM orders",
            {"date_trunc"},
        ),
        (
            "SELECT extract(year from order_purchase_timestamp) FROM orders",
            {"date_trunc"},
        ),
        (
            "SELECT to_char(order_purchase_timestamp, 'YYYY-MM') FROM orders",
            {"date_trunc"},
        ),
        (
            "SELECT count(*) FROM orders WHERE order_purchase_timestamp >= '2018-01-01'",
            {"count", "time_filter"},
        ),
        ("SELECT coalesce(price, 0) FROM order_items", {"null_handling"}),
        (
            "SELECT count(*) FROM orders o LEFT JOIN order_items oi ON o.order_id = oi.order_id",
            {"count", "join", "null_handling"},
        ),
    ],
)
def test_infer_operators_positive(sql, expected):
    assert infer_operators(sql) == expected


# ---------- infer_operators：负例（不应触发） ----------

def test_order_by_without_limit_is_not_order_limit():
    assert "order_limit" not in infer_operators(
        "SELECT * FROM orders ORDER BY order_purchase_timestamp DESC"
    )


def test_limit_without_order_is_not_order_limit():
    assert "order_limit" not in infer_operators("SELECT * FROM orders LIMIT 10")


def test_nulls_last_is_not_null_handling():
    ops = infer_operators(
        "SELECT avg(price) FROM order_items ORDER BY 1 DESC NULLS LAST"
    )
    assert "null_handling" not in ops
    assert ops == {"avg"}


def test_no_aggregates_yields_empty():
    assert infer_operators("SELECT order_id FROM orders") == set()


# ---------- infer_tables ----------

def test_infer_tables_excludes_cte_alias():
    sql = (
        "WITH x AS (SELECT order_id FROM orders) "
        "SELECT count(*) FROM x JOIN customers c ON x.order_id = c.customer_id"
    )
    assert infer_tables(sql) == {"orders", "customers"}


def test_infer_tables_basic():
    assert infer_tables("SELECT count(*) FROM orders") == {"orders"}


# ---------- check_labels ----------

def test_check_labels_clean_returns_empty():
    sql = "SELECT count(*) FROM orders WHERE order_purchase_timestamp >= '2018-01-01'"
    assert check_labels("t", sql, ["orders"], ["count", "time_filter"]) == []


def test_check_labels_over_labeled_operator():
    sql = "SELECT count(*) FROM orders"
    issues = check_labels("t", sql, ["orders"], ["count", "sum"])
    assert any("多标" in i and "sum" in i for i in issues)


def test_check_labels_under_labeled_operator():
    sql = "SELECT count(*) FROM orders GROUP BY order_status"
    issues = check_labels("t", sql, ["orders"], ["count"])
    assert any("漏标" in i and "group_by" in i for i in issues)


def test_check_labels_table_mismatch():
    issues = check_labels("t", "SELECT count(*) FROM orders", ["sellers"], ["count"])
    assert any("漏标" in i and "orders" in i for i in issues)
    assert any("多标" in i and "sellers" in i for i in issues)


def test_check_labels_parse_failure_reported():
    issues = check_labels("t", "SELECT * FROM WHERE", ["orders"], ["count"])
    assert issues and any("解析失败" in i for i in issues)


# ---------- 真实 gold 集：标签与 SQL 全量一致 ----------

def test_gold_json_has_zero_label_issues():
    raw = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    assert validate_raw_samples(raw) == []
