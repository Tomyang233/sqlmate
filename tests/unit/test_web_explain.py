"""阶段 6.1 解释与溯源：一句话结论与 SQL 表列核对。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlmate.web.presentation.explain import build_summary, trace_sql


def _sentences(text: str) -> int:
    return text.count("。")


def test_summary_single_row_lists_values():
    text = build_summary(["n"], [(990,)])
    assert text == "查询返回 1 行：n = 990。"


def test_summary_single_row_formats_numbers_and_caps_columns():
    text = build_summary(
        ["a", "b", "c", "d", "e"],
        [(Decimal("1234.5"), 2, "x", None, 5)],
    )
    assert "a = 1,234.50" in text
    assert "d = （空）" in text
    assert text.endswith("等。")
    assert _sentences(text) == 1


def test_summary_multi_row_reports_high_and_low_with_label():
    text = build_summary(
        ["category", "sales"],
        [
            ("health_beauty", Decimal("1234567.891")),
            ("bed_bath_table", Decimal("222.5")),
            ("sports_leisure", None),
        ],
    )
    assert text == "共 3 行，health_beauty 的 sales 最高（1,234,567.89），bed_bath_table 最低（222.50）。"


def test_summary_multi_row_uses_temporal_label():
    text = build_summary(
        ["month", "sales"],
        [(datetime(2018, 8, 1), 10.0), (datetime(2018, 9, 1), 30.0)],
    )
    assert "2018-09-01 的 sales 最高（30）" in text
    assert "2018-08-01 最低（10）" in text


def test_summary_without_label_column_reports_range_only():
    text = build_summary(["v"], [(1,), (5,)])
    assert text == "共 2 行，v 最高为 5，最低为 1。"


def test_summary_without_numeric_column():
    text = build_summary(["a", "b"], [("x", "y"), ("z", "w")])
    assert text == "共 2 行，结果中没有数值列。"


def test_summary_empty_result():
    assert build_summary(["a"], []) == "当前筛选条件下没有匹配的数据。"


def test_summary_execution_error():
    assert build_summary([], [], error_code="syntax_error") == "查询未执行成功，暂无结论。"


def test_summary_truncated_adds_second_sentence_only():
    text = build_summary(["v"], [(1,), (2,)], truncated=True)
    assert _sentences(text) == 2
    assert text.endswith("结果达到沙箱行数上限，结论仅基于已返回部分。")


def test_summary_strips_periods_from_data_labels():
    text = build_summary(
        ["label", "v"],
        [("a。" * 60, 2), ("b。", 1)],
    )
    assert _sentences(text) <= 2
    assert "…" in text


def test_trace_resolves_alias_columns():
    trace = trace_sql(
        "SELECT p.product_category_name, SUM(oi.price) AS sales "
        "FROM order_items oi JOIN products p ON oi.product_id = p.product_id "
        "GROUP BY p.product_category_name ORDER BY sales DESC"
    )
    assert trace.parse_ok is True
    assert trace.unknown == ()
    names = [table.name for table in trace.tables]
    assert names == ["order_items", "products"]
    by_name = {table.name: table for table in trace.tables}
    assert by_name["order_items"].columns == ("price", "product_id")
    assert by_name["products"].columns == ("product_category_name", "product_id")
    assert by_name["products"].description


def test_trace_unqualified_column_resolves_to_single_owner():
    trace = trace_sql("SELECT customer_state, count(*) FROM customers GROUP BY customer_state")
    assert trace.tables[0].name == "customers"
    assert trace.tables[0].columns == ("customer_state",)


def test_trace_reports_unknown_table_and_columns():
    trace = trace_sql("SELECT foo, nope FROM missing_table")
    assert trace.parse_ok is True
    assert trace.tables == ()
    assert trace.unknown == ("missing_table", "foo", "nope")


def test_trace_reports_unknown_qualified_column():
    trace = trace_sql("SELECT o.not_a_column FROM orders o")
    assert trace.unknown == ("orders.not_a_column",)


def test_trace_ignores_select_alias_in_order_by():
    trace = trace_sql("SELECT count(*) AS n FROM orders ORDER BY n")
    assert trace.unknown == ()
    assert trace.tables[0].columns == ()


def test_trace_excludes_cte_names():
    trace = trace_sql(
        "WITH monthly AS (SELECT date_trunc('month', order_purchase_timestamp) AS m "
        "FROM orders) SELECT * FROM monthly"
    )
    assert [table.name for table in trace.tables] == ["orders"]
    assert trace.tables[0].columns == ("order_purchase_timestamp",)
    assert trace.unknown == ()


def test_trace_unparseable_sql():
    trace = trace_sql("not sql at all")
    assert trace.parse_ok is False
    assert trace.tables == ()
    assert trace.unknown == ()
