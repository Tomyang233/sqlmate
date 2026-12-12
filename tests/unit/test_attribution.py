import pytest

from sqlmate.evaluation.adjudication.attribution import (
    UNKNOWN_LABEL,
    attribute_semantic,
    extract_features,
    normalize_sql,
)
from sqlmate.evaluation.dataset.dataset import Ambiguity, EvalSample
from sqlmate.execution.sandbox import SandboxResult


def _sample(gold_sql: str, category: str = "clear", ambiguity: Ambiguity | None = None) -> EvalSample:
    return EvalSample(
        id="case",
        question="问题",
        gold_sql=gold_sql,
        category=category,
        ambiguity=ambiguity,
    )


def _label(gold_sql: str, pred_sql: str, **kwargs) -> str:
    return attribute_semantic(_sample(gold_sql), pred_sql, **kwargs).label


def test_wrong_table():
    assert (
        _label("SELECT count(*) FROM orders", "SELECT count(*) FROM customers")
        == "wrong_table"
    )


def test_wrong_join_path():
    gold = (
        "SELECT count(*) FROM orders o JOIN customers c "
        "ON o.customer_id = c.customer_id"
    )
    pred = (
        "SELECT count(*) FROM orders o JOIN customers c "
        "ON o.order_id = c.customer_id"
    )
    assert _label(gold, pred) == "wrong_join_path"


def test_wrong_time_basis():
    gold = (
        "SELECT count(*) FROM orders "
        "WHERE order_purchase_timestamp >= '2018-08-01' "
        "AND order_purchase_timestamp < '2018-09-01'"
    )
    pred = (
        "SELECT count(*) FROM orders "
        "WHERE order_approved_at >= '2018-08-01' "
        "AND order_approved_at < '2018-09-01'"
    )
    assert _label(gold, pred) == "wrong_time_basis"


def test_wrong_time_granularity():
    gold = (
        "SELECT date_trunc('month', order_purchase_timestamp) AS period, count(*) "
        "FROM orders GROUP BY 1"
    )
    pred = (
        "SELECT date_trunc('week', order_purchase_timestamp) AS period, count(*) "
        "FROM orders GROUP BY 1"
    )
    assert _label(gold, pred) == "wrong_time_basis"


def test_wrong_time_column_in_projection():
    gold = (
        "SELECT avg(EXTRACT(EPOCH FROM "
        "(order_delivered_customer_date - order_purchase_timestamp))) FROM orders"
    )
    pred = (
        "SELECT avg(EXTRACT(EPOCH FROM "
        "(order_delivered_customer_date - order_approved_at))) FROM orders"
    )
    assert _label(gold, pred) == "wrong_time_basis"


def test_wrong_aggregation_grain():
    gold = (
        "SELECT avg(total) FROM "
        "(SELECT order_id, sum(payment_value) AS total FROM order_payments "
        "GROUP BY order_id) t"
    )
    pred = "SELECT avg(payment_value) FROM order_payments"
    assert _label(gold, pred) == "wrong_aggregation_grain"


def test_wrong_filter():
    gold = (
        "SELECT count(*) FROM order_payments "
        "WHERE payment_type = 'credit_card'"
    )
    assert _label(gold, "SELECT count(*) FROM order_payments") == "wrong_filter"


def test_wrong_filter_negation():
    gold = "SELECT count(*) FROM order_payments WHERE payment_type IN ('credit_card')"
    pred = "SELECT count(*) FROM order_payments WHERE payment_type NOT IN ('credit_card')"
    assert _label(gold, pred) == "wrong_filter"


def test_wrong_column():
    gold = "SELECT sum(oi.price) FROM order_items oi"
    pred = "SELECT sum(oi.freight_value) FROM order_items oi"
    assert _label(gold, pred) == "wrong_column"


def test_wrong_result_shape():
    gold = (
        "SELECT seller_id, count(*) AS n FROM order_items "
        "GROUP BY seller_id ORDER BY n DESC LIMIT 5"
    )
    pred = (
        "SELECT seller_id, count(*) AS n FROM order_items "
        "GROUP BY seller_id ORDER BY n DESC LIMIT 10"
    )
    assert _label(gold, pred) == "wrong_result_shape"


def test_identical_structure_is_unknown():
    sql = "SELECT count(*) FROM orders"
    result = attribute_semantic(
        _sample(sql), sql, compare_reason="结果集内容不一致"
    )
    assert result.label == UNKNOWN_LABEL
    assert result.evidence["compare_reason"] == "结果集内容不一致"


def test_unparseable_pred_is_unknown():
    assert _label("SELECT count(*) FROM orders", "SELEC bork") == UNKNOWN_LABEL


def test_table_error_has_priority_over_filter():
    gold = (
        "SELECT count(*) FROM orders "
        "WHERE order_status = 'delivered'"
    )
    pred = "SELECT count(*) FROM customers WHERE customer_state = 'SP'"
    assert _label(gold, pred) == "wrong_table"


@pytest.mark.parametrize(
    "gold,pred",
    [
        (
            "WITH t AS (SELECT * FROM orders) SELECT count(*) FROM t",
            "SELECT count(*) FROM orders",
        ),
        (
            "SELECT c.customer_state, count(*) AS n FROM orders o "
            "JOIN customers c ON o.customer_id = c.customer_id GROUP BY 1",
            "SELECT c.customer_state, count(*) AS n FROM orders o "
            "JOIN customers c ON o.customer_id = c.customer_id "
            "GROUP BY c.customer_state",
        ),
    ],
)
def test_cte_and_group_by_equivalence_are_not_mislabeled(gold: str, pred: str):
    assert _label(gold, pred) == UNKNOWN_LABEL


def test_features_exclude_cte_alias_from_tables():
    features = extract_features(
        "WITH t AS (SELECT * FROM orders) SELECT count(*) FROM t"
    )
    assert features is not None
    assert features.tables == frozenset({"orders"})


def test_ambiguous_intent_by_normalized_sql():
    gold = (
        "SELECT count(*) AS n FROM orders WHERE order_purchase_timestamp >= "
        "(SELECT max(order_purchase_timestamp) - interval '30 days' FROM orders)"
    )
    alternative = (
        "SELECT count(*) AS n FROM orders WHERE order_purchase_timestamp >= "
        "date_trunc('month', (SELECT max(order_purchase_timestamp) FROM orders))"
    )
    sample = _sample(
        gold,
        category="ambiguous",
        ambiguity=Ambiguity(
            slot="time_range",
            user_intent="近 30 天滚动窗口",
            candidate_sqls=(gold, alternative),
        ),
    )

    result = attribute_semantic(
        sample,
        f"  {alternative.upper()}  ",
        compare_reason="结果集内容不一致",
    )

    assert result.label == "ambiguous_intent"
    assert result.evidence["candidate_index"] == 1
    assert result.evidence["slot"] == "time_range"
    assert normalize_sql(alternative) == normalize_sql(
        f"  {alternative.upper()}  "
    )


def test_ambiguous_intent_by_result_equivalence():
    gold = "SELECT count(*) AS n FROM orders"
    alternative = "SELECT count(order_id) AS n FROM orders"
    sample = _sample(
        gold,
        category="ambiguous",
        ambiguity=Ambiguity(
            slot="count_grain", user_intent="订单数", candidate_sqls=(gold, alternative)
        ),
    )

    calls: list[str] = []

    def fake_execute(sql: str) -> SandboxResult:
        calls.append(sql)
        return SandboxResult(ok=True, columns=["n"], rows=[(42,)], row_count=1)

    result = attribute_semantic(
        sample,
        "SELECT count(*) AS n FROM orders WHERE customer_id IS NOT NULL",
        pred_result=SandboxResult(ok=True, columns=["n"], rows=[(42,)], row_count=1),
        execute=fake_execute,
    )

    assert result.label == "ambiguous_intent"
    assert result.evidence["candidate_index"] == 1
    assert calls == [alternative]


# ---------------------------------------------------------------------------
# SC-008：时间谓词语义归一化（EXTRACT(YEAR)=YYYY ↔ 半开区间）与 IS NULL 归类
# ---------------------------------------------------------------------------


def test_extract_year_equals_half_open_range_not_time_basis():
    """`EXTRACT(YEAR FROM col) = 2017` 与半开区间 [2017-01-01, 2018-01-01) 语义等价，
    无其他差异时不应触发 wrong_time_basis（应归为 unknown）。"""
    gold = (
        "SELECT count(*) FROM orders "
        "WHERE order_purchase_timestamp >= '2017-01-01' "
        "AND order_purchase_timestamp < '2018-01-01'"
    )
    pred = (
        "SELECT count(*) FROM orders "
        "WHERE EXTRACT(YEAR FROM order_purchase_timestamp) = 2017"
    )
    assert _label(gold, pred) == UNKNOWN_LABEL


def test_different_year_is_still_time_basis():
    """年份不同时，归一化后仍能识别为时间口径差异。"""
    gold = (
        "SELECT count(*) FROM orders "
        "WHERE order_purchase_timestamp >= '2017-01-01' "
        "AND order_purchase_timestamp < '2018-01-01'"
    )
    pred = (
        "SELECT count(*) FROM orders "
        "WHERE EXTRACT(YEAR FROM order_purchase_timestamp) = 2018"
    )
    assert _label(gold, pred) == "wrong_time_basis"


def test_is_not_null_on_time_column_is_filter_not_time():
    """对时间列的 `IS NOT NULL` 属于 null 策略（过滤），不是时间口径；
    不应抢占 wrong_filter 的判定。"""
    gold = "SELECT count(*) FROM orders WHERE order_status = 'delivered'"
    pred = (
        "SELECT count(*) FROM orders "
        "WHERE order_status = 'delivered' "
        "AND order_purchase_timestamp IS NOT NULL"
    )
    assert _label(gold, pred) == "wrong_filter"


# ---------------------------------------------------------------------------
# SC-009：wrong_table 降级（多表 / 换表取列时不判 wrong_table）
# ---------------------------------------------------------------------------


def test_superset_table_downgrades_to_filter():
    """预测多 join 一张表（超集）但根因是过滤不同 → wrong_filter，不是 wrong_table。"""
    gold = "SELECT count(*) FROM orders WHERE order_status = 'delivered'"
    pred = (
        "SELECT count(*) FROM orders o "
        "JOIN customers c ON o.customer_id = c.customer_id "
        "WHERE order_status = 'canceled'"
    )
    assert _label(gold, pred) == "wrong_filter"


def test_replaced_table_with_agg_diff_not_wrong_table():
    """替换表且聚合参数不同（换金额来源）→ 不是 wrong_table。"""
    gold = "SELECT sum(payment_value) FROM order_payments"
    pred = "SELECT sum(price) FROM order_items"
    assert _label(gold, pred) != "wrong_table"
    assert _label(gold, pred) == "wrong_column"


def test_full_replace_without_specific_diff_is_wrong_table():
    """完全替换表且无聚合参数 / 投影差异 → 仍判 wrong_table（优先级高于 filter）。"""
    gold = "SELECT count(*) FROM orders WHERE order_status = 'delivered'"
    pred = "SELECT count(*) FROM customers WHERE customer_state = 'SP'"
    assert _label(gold, pred) == "wrong_table"


# ---------------------------------------------------------------------------
# 修复前 run 校准回归：9 条真实失败样本，断言修复后的归因标签
# ---------------------------------------------------------------------------

_CLEAR_008_GOLD = (
    "SELECT date_trunc('month', o.order_purchase_timestamp) AS month, sum(oi.price) AS gmv "
    "FROM orders o JOIN order_items oi ON o.order_id = oi.order_id "
    "WHERE o.order_purchase_timestamp >= '2017-01-01' "
    "AND o.order_purchase_timestamp < '2018-01-01' GROUP BY 1 ORDER BY 1"
)
_CLEAR_008_PRED = (
    "SELECT date_trunc('month', o.order_purchase_timestamp) AS month, "
    "SUM(oi.price) AS sales_amount FROM orders o "
    "JOIN order_items oi ON o.order_id = oi.order_id "
    "WHERE o.order_status != 'canceled' "
    "AND EXTRACT(YEAR FROM o.order_purchase_timestamp) = 2017 "
    "GROUP BY date_trunc('month', o.order_purchase_timestamp) ORDER BY month"
)

_CLEAR_009_GOLD = (
    "SELECT avg(EXTRACT(EPOCH FROM "
    "(order_delivered_customer_date - order_purchase_timestamp)) / 86400) AS avg_days "
    "FROM orders WHERE order_delivered_customer_date IS NOT NULL"
)
_CLEAR_009_PRED = (
    "SELECT AVG(EXTRACT(EPOCH FROM "
    "(order_delivered_customer_date - order_purchase_timestamp)) / 86400.0) "
    "AS avg_delivery_days FROM orders "
    "WHERE order_status = 'delivered' "
    "AND order_delivered_customer_date IS NOT NULL "
    "AND order_purchase_timestamp IS NOT NULL"
)

_AMBIGUOUS_001_GOLD = (
    "SELECT count(*) AS n FROM orders WHERE order_purchase_timestamp >= "
    "(SELECT max(order_purchase_timestamp) - interval '30 days' FROM orders)"
)
_AMBIGUOUS_001_PRED = (
    "SELECT COUNT(*) AS order_count FROM orders "
    "WHERE order_purchase_timestamp >= date_trunc('month', CURRENT_DATE) - INTERVAL '1 month' "
    "AND order_purchase_timestamp < date_trunc('month', CURRENT_DATE)"
)

_AMBIGUOUS_002_GOLD = (
    "SELECT p.product_category_name, sum(oi.price) AS amount "
    "FROM order_items oi JOIN products p ON oi.product_id = p.product_id "
    "WHERE p.product_category_name IS NOT NULL "
    "GROUP BY p.product_category_name ORDER BY amount DESC LIMIT 1"
)
_AMBIGUOUS_002_PRED = (
    "SELECT p.product_category_name, SUM(oi.price) AS total_sales "
    "FROM order_items oi JOIN orders o ON oi.order_id = o.order_id "
    "JOIN products p ON oi.product_id = p.product_id "
    "WHERE o.order_status NOT IN ('canceled', 'unavailable') "
    "GROUP BY p.product_category_name ORDER BY total_sales DESC LIMIT 1"
)

_AMBIGUOUS_005_GOLD = (
    "SELECT seller_id, count(*) AS n FROM order_items "
    "GROUP BY seller_id ORDER BY n DESC LIMIT 1"
)
_AMBIGUOUS_005_PRED = (
    "SELECT s.seller_id, s.seller_city, s.seller_state, COUNT(oi.order_item_id) AS total_sold "
    "FROM sellers s JOIN order_items oi ON s.seller_id = oi.seller_id "
    "GROUP BY s.seller_id, s.seller_city, s.seller_state "
    "ORDER BY total_sold DESC LIMIT 1"
)

_AMBIGUOUS_006_GOLD = (
    "SELECT c.customer_state, avg(p.total) AS avg_amount "
    "FROM orders o JOIN customers c ON c.customer_id = o.customer_id "
    "JOIN (SELECT order_id, sum(payment_value) AS total "
    "FROM order_payments GROUP BY order_id) p ON p.order_id = o.order_id "
    "GROUP BY c.customer_state ORDER BY c.customer_state"
)
_AMBIGUOUS_006_PRED = (
    "SELECT c.customer_state, AVG(o.total_order_value) AS avg_order_value "
    "FROM customers c JOIN ( "
    "SELECT o.customer_id, SUM(oi.price + oi.freight_value) AS total_order_value "
    "FROM orders o JOIN order_items oi ON o.order_id = oi.order_id "
    "WHERE o.order_status NOT IN ('canceled', 'unavailable') "
    "GROUP BY o.customer_id) o ON c.customer_id = o.customer_id "
    "GROUP BY c.customer_state ORDER BY avg_order_value DESC"
)

_EDGE_002_GOLD = (
    "SELECT t.product_category_name_english, count(*) AS n "
    "FROM order_items oi JOIN products p ON oi.product_id = p.product_id "
    "JOIN product_category_translation t "
    "ON p.product_category_name = t.product_category_name "
    "WHERE t.product_category_name_english IS NOT NULL "
    "GROUP BY t.product_category_name_english ORDER BY n DESC"
)
_EDGE_002_PRED = (
    "SELECT COALESCE(pct.product_category_name_english, 'unknown') AS category_english, "
    "COUNT(oi.product_id) AS item_count FROM order_items oi "
    "LEFT JOIN products p ON oi.product_id = p.product_id "
    "LEFT JOIN product_category_translation pct "
    "ON p.product_category_name = pct.product_category_name "
    "GROUP BY pct.product_category_name_english ORDER BY item_count DESC"
)

_EDGE_007_GOLD = (
    "SELECT count(*) AS n FROM orders WHERE order_delivered_customer_date IS NULL"
)
_EDGE_007_PRED = (
    "SELECT COUNT(*) FROM orders "
    "WHERE order_status = 'delivered' AND order_delivered_customer_date IS NULL"
)

_EDGE_008_GOLD = (
    "SELECT date_trunc('month', o.order_purchase_timestamp) AS month, sum(oi.price) AS amount "
    "FROM orders o JOIN order_items oi ON o.order_id = oi.order_id "
    "WHERE o.order_purchase_timestamp >= '2018-01-01' "
    "AND o.order_purchase_timestamp < '2019-01-01' GROUP BY 1 ORDER BY 1"
)
_EDGE_008_PRED = (
    "SELECT date_trunc('month', o.order_purchase_timestamp) AS month, "
    "SUM(oi.price) AS sales_amount FROM orders o "
    "JOIN order_items oi ON o.order_id = oi.order_id "
    "WHERE o.order_status != 'canceled' "
    "AND o.order_purchase_timestamp >= '2018-01-01' "
    "AND o.order_purchase_timestamp < '2019-01-01' "
    "GROUP BY date_trunc('month', o.order_purchase_timestamp) ORDER BY month"
)


@pytest.mark.parametrize(
    "gold,pred,expected",
    [
        # SC-008：时间谓词误判修复
        (_CLEAR_008_GOLD, _CLEAR_008_PRED, "wrong_filter"),
        (_CLEAR_009_GOLD, _CLEAR_009_PRED, "wrong_filter"),
        # 真实时间口径分歧仍应判对
        (_AMBIGUOUS_001_GOLD, _AMBIGUOUS_001_PRED, "wrong_time_basis"),
        # SC-009：wrong_table 降级
        (_AMBIGUOUS_002_GOLD, _AMBIGUOUS_002_PRED, "wrong_filter"),
        # 以下两条当前静态规则下落到 wrong_aggregation_grain（group_by 差异可见），
        # 人工根因是多输出列 / 金额口径（业务语义）；核心断言是不再误判为 wrong_table。
        (_AMBIGUOUS_005_GOLD, _AMBIGUOUS_005_PRED, "wrong_aggregation_grain"),
        (_AMBIGUOUS_006_GOLD, _AMBIGUOUS_006_PRED, "wrong_aggregation_grain"),
        # 回归：标签不变
        (_EDGE_002_GOLD, _EDGE_002_PRED, "wrong_join_path"),
        (_EDGE_007_GOLD, _EDGE_007_PRED, "wrong_filter"),
        (_EDGE_008_GOLD, _EDGE_008_PRED, "wrong_filter"),
    ],
)
def test_diag_calibration_regression(gold: str, pred: str, expected: str):
    assert _label(gold, pred) == expected


def test_diag_no_wrong_table_for_superset_or_replaced_cases():
    """核心修复目标：SC-009 涉及的 3 条样本不再被归因为 wrong_table。"""
    for gold, pred in [
        (_AMBIGUOUS_002_GOLD, _AMBIGUOUS_002_PRED),
        (_AMBIGUOUS_005_GOLD, _AMBIGUOUS_005_PRED),
        (_AMBIGUOUS_006_GOLD, _AMBIGUOUS_006_PRED),
    ]:
        assert _label(gold, pred) != "wrong_table"
