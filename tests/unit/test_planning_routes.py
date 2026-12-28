import pytest

from sqlmate.agent.clarify.context import ClarificationContext
from sqlmate.agent import planning_routes as routes
from sqlmate.agent.planning_routes import ProbeSpec, RouteRule, build_probe_plan


@pytest.mark.parametrize(("question", "column"), [
    ("每个商品品类卖出多少件？", "product_category_name"),
    ("按品类统计，是否包含空品类？", "product_category_name"),
    ("按月统计订单数。", "order_purchase_timestamp"),
    ("按下单日期统计订单数。", "order_purchase_timestamp"),
    ("每天签收多少订单？", "order_delivered_customer_date"),
    ("按月汇总预计送达的订单。", "order_estimated_delivery_date"),
    ("逐日统计获批的订单数。", "order_approved_at"),
    ("每天有多少订单实际发货？", "order_delivered_carrier_date"),
    ("每月发货截止的商品有多少件？", "shipping_limit_date"),
    ("2018 年 8 月下单的订单数是多少？", None),
    ("列出销量最高的 10 款玩具。", None),
    ("按类别统计客户评价。", None),
    ("支付方式有哪几种？", None),
])
def test_matches_common_business_patterns(question, column):
    plan = build_probe_plan(question, None)
    assert tuple(probe.column for probe in plan.required) == ((column,) if column else ())
    assert plan.version == routes.PROBE_ROUTE_VERSION


@pytest.mark.parametrize("policy", [
    "包含空品类。", "不包含空品类。", "把空品类单列一组。", "排除没有品类的商品。",
    "只统计有明确品类的商品。", "空品类归为未知。", "product_category_name IS NOT NULL。",
])
def test_explicit_null_policy_only_skips_category_rule(policy):
    plan = build_probe_plan(f"按月统计各商品品类的订单数。{policy}")
    assert plan.rule_ids == ("order_activity_date",)


@pytest.mark.parametrize("format_text", [
    "按YYYY-MM-DD格式输出。", "保留时间戳。", "日期格式为年/月/日。", "用 PostgreSQL date 类型。",
    "只输出日期。", "不带时分秒。", "输出 yyyy/mm/dd。", "日期列输出为 DATE。",
    "格式为 2018-08-01。",
])
def test_explicit_date_format_only_skips_date_rules(format_text):
    plan = build_probe_plan(f"按月统计各商品品类的订单数。{format_text}")
    assert plan.rule_ids == ("category_null_policy",)


def test_confirmed_clarifications_participate_in_matching():
    question = "按月统计各商品品类的订单数。"
    answer = ClarificationContext("null_policy", "include_unknown").to_prompt()
    assert build_probe_plan(question, answer).rule_ids == ("order_activity_date",)
    assert build_probe_plan(question, "日期格式：YYYY-MM").rule_ids == ("category_null_policy",)
    assert build_probe_plan("统计订单数", "按每天的签收日期分组").rule_ids == ("delivery_date",)


def test_rule_priority_caps_plan_at_three():
    plan = build_probe_plan("按月统计各商品品类的下单、签收、预计送达和获批订单数。")
    assert plan.rule_ids == ("category_null_policy", "purchase_date", "delivery_date")
    assert [p.column for p in plan.required] == [
        "product_category_name", "order_purchase_timestamp", "order_delivered_customer_date",
    ]


def test_deduplication_preserves_the_first_probe_and_rule_order(monkeypatch):
    first = ProbeSpec("sample_values", "orders", "order_purchase_timestamp", 5)
    same_column = ProbeSpec("sample_values", "orders", "order_purchase_timestamp", 10)
    next_probe = ProbeSpec("sample_values", "orders", "order_delivered_customer_date", 10)
    monkeypatch.setattr(routes, "ROUTE_RULES", (
        RouteRule("first", "1", lambda *_: True, (first,), "first"),
        RouteRule("duplicate", "1", lambda *_: True, (same_column,), "duplicate"),
        RouteRule("next", "1", lambda *_: True, (same_column, next_probe), "next"),
    ))
    plan = build_probe_plan("查询")
    assert plan.required == (first, next_probe)
    assert plan.rule_ids == ("first", "next")
