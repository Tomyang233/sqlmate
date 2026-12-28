import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import sqlglot

from sqlmate.agent.planning import loop as planning
from sqlmate.agent.planning.output_labels import required_output_labels
from sqlmate.agent.planning.probe_constraints import (
    PROBE_CONSTRAINT_MISMATCH, _exclusive_anchor_upper_bound, probe_constraint_feedback,
)
from sqlmate.agent.clarify import loop
from sqlmate.execution import sandbox


def response(action):
    return SimpleNamespace(
        content=action if isinstance(action, str) else json.dumps(action),
        usage_metadata={"input_tokens": 64, "output_tokens": 16, "total_tokens": 80},
    )


def model(*actions):
    return Mock(invoke=Mock(side_effect=[response(action) for action in actions]))


def submit(sql):
    return {"action": "submit", "sql": sql}


@pytest.fixture
def execute(monkeypatch):
    db = Mock(return_value=sandbox.SandboxResult(
        ok=True, columns=["value"], rows=[("SP",)], row_count=1, column_type_oids=[25],
    ))
    monkeypatch.setattr(sandbox, "execute_sql", db)
    monkeypatch.setattr(loop, "execute_sql", db)
    return db


@pytest.fixture
def entry(monkeypatch):
    from sqlmate.agent.clarify.detect import DetectionResult
    detected = Mock(return_value=DetectionResult(slot=None))
    monkeypatch.setattr(loop, "detect_ambiguity", detected)
    return detected


@pytest.mark.parametrize(("question", "sql", "kind"), [
    (
        "已签收订单从下单到签收的平均配送天数是多少？",
        "SELECT AVG(order_delivered_customer_date - order_purchase_timestamp) FROM orders",
        "duration_days",
    ),
    (
        "我在2017年和2018年分别下了多少笔订单？每年第一次和最后一次下单日期分别是哪天？",
        "SELECT EXTRACT(YEAR FROM order_purchase_timestamp)::int AS year, "
        "MIN(order_purchase_timestamp), MAX(order_purchase_timestamp) FROM orders GROUP BY 1",
        "date_output",
    ),
    (
        "最近一个月的订单数是多少？",
        "SELECT COUNT(*) FROM orders WHERE order_purchase_timestamp >= "
        "(SELECT MAX(order_purchase_timestamp) FROM orders) - INTERVAL '30 days' "
        "AND order_purchase_timestamp < (SELECT MAX(order_purchase_timestamp) FROM orders)",
        "time_anchor",
    ),
])
def test_probe_constraints_catch_v5_semantic_regressions(question, sql, kind):
    feedback = probe_constraint_feedback(question, "", sql)
    assert feedback is not None and feedback[0] == kind
    assert "保留" in feedback[1]


@pytest.mark.parametrize(("question", "sql"), [
    (
        "已签收订单从下单到签收的平均配送天数是多少？",
        "SELECT AVG(EXTRACT(EPOCH FROM (order_delivered_customer_date - order_purchase_timestamp)) / 86400.0) "
        "FROM orders WHERE order_delivered_customer_date IS NOT NULL",
    ),
    (
        "我在2017年和2018年分别下了多少笔订单？每年第一次和最后一次下单日期分别是哪天？",
        "SELECT EXTRACT(YEAR FROM o.order_purchase_timestamp)::int AS year, COUNT(DISTINCT o.order_id), "
        "MIN(o.order_purchase_timestamp)::date, MAX(o.order_purchase_timestamp)::date "
        "FROM orders o JOIN customers c ON o.customer_id = c.customer_id GROUP BY 1",
    ),
    (
        "最近一个月的订单数是多少？",
        "WITH anchor AS (SELECT MAX(order_purchase_timestamp) AS max_ts FROM orders) "
        "SELECT COUNT(*) FROM orders, anchor WHERE order_purchase_timestamp >= max_ts - INTERVAL '30 days' "
        "AND order_purchase_timestamp <= max_ts",
    ),
    (
        "截至2018-01-01的订单数是多少？",
        "SELECT COUNT(*) FROM orders WHERE order_purchase_timestamp < TIMESTAMP '2018-01-01'",
    ),
    ("SELECT 1", "SELECT 1"),
])
def test_probe_constraints_do_not_reject_valid_candidates(question, sql):
    assert probe_constraint_feedback(question, "", sql) is None


def test_ordered_category_labels_are_recognized_without_prior_definitions():
    question = "已签收的订单中，提前到、准时到和晚到的各有多少笔？按提前、准时、晚到的顺序列出，没有订单的类别不显示。"
    assert required_output_labels(question) == ("提前", "准时", "晚到")
    assert required_output_labels("请按州、城市的顺序输出两列。") == ()


def test_constraint_feedback_drives_revision_without_exposing_raw_diagnostics(entry, execute):
    bad = "SELECT AVG(order_delivered_customer_date - order_purchase_timestamp) FROM orders"
    good = "SELECT AVG(EXTRACT(EPOCH FROM (order_delivered_customer_date - order_purchase_timestamp)) / 86400.0) FROM orders"
    execute.side_effect = [
        sandbox.SandboxResult(ok=True, columns=["avg"], rows=[(12.5,)], row_count=1),
        sandbox.SandboxResult(ok=True, columns=["avg"], rows=[(12.5,)], row_count=1),
    ]
    query_model = model(submit(bad), submit(good))
    result = loop.run_clarification(
        "已签收订单从下单到签收的平均配送天数是多少？", answer_callback=lambda _: None,
        sql_model=query_model, planning_limits=planning.PlanningLimits(), max_turns=1,
    )
    steps = result.turns[0].planning["steps"]
    assert result.final_sql == good
    assert steps[0]["status"] == PROBE_CONSTRAINT_MISMATCH
    assert steps[0]["repair_hint_kind"] == "duration_days"
    revision_prompt = query_model.invoke.call_args_list[1].args[0][-1].content
    assert "EXTRACT(EPOCH FROM" in revision_prompt
    assert "保留原筛选条件和分组口径" in revision_prompt
    assert result.turns[0].planning["terminal"]["budget"]["revisions"] == 1


def test_exclusive_anchor_upper_bound_returns_boolean_false():
    tree = sqlglot.parse_one(
        "SELECT COUNT(*) FROM orders WHERE order_purchase_timestamp < TIMESTAMP '2018-01-01'",
        read="postgres",
    )
    assert _exclusive_anchor_upper_bound(tree) is False
