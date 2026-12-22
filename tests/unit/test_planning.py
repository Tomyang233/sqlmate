import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from sqlmate.agent import planning
from sqlmate.agent.clarify import loop
from sqlmate.agent.clarify.detect import DetectionResult
from sqlmate.execution import sandbox
from sqlmate.orchestration import graph as orchestration


def tool(name, **arguments):
    return {"action": "tool", "name": name, "arguments": arguments}


def submit(sql):
    return {"action": "submit", "sql": sql}


def clarify(slot="sales_volume"):
    return {"action": "clarify", "slot": slot}


def model(*actions):
    return Mock(invoke=Mock(side_effect=[
        SimpleNamespace(
            content=json.dumps(action),
            usage_metadata={"input_tokens": 64, "output_tokens": 16, "total_tokens": 80},
        ) for action in actions
    ]))


@pytest.fixture
def execute(monkeypatch):
    db = Mock(return_value=sandbox.SandboxResult(
        ok=True, columns=["value"], rows=[("SP",)], row_count=1, column_type_oids=[25],
    ))
    monkeypatch.setattr(sandbox, "execute_sql", db)
    return db


@pytest.fixture
def entry(monkeypatch):
    detected = Mock(return_value=DetectionResult(slot=None))
    monkeypatch.setattr(loop, "detect_ambiguity", detected)
    return detected


def run(query_model, limits=None, *, max_turns=1):
    return loop.run_clarification(
        "找出客户州", answer_callback=lambda _: "by_orders", sql_model=query_model,
        planning_limits=limits or planning.PlanningLimits(), max_turns=max_turns,
        statement_timeout_ms=300, max_rows=20,
    )


def test_direct_submit_accepts_empty(entry, execute):
    execute.return_value = sandbox.SandboxResult(ok=True, columns=["value"])
    sql = "SELECT customer_state FROM customers WHERE FALSE"
    result = run(model(submit(sql)))
    final = result.turns[0]
    assert final.execution_ok and final.execution.row_count == 0
    assert final.sql == sql and final.ex is None
    assert len(result.turns) == result.final_turn == 1
    execute.assert_called_once()
    assert execute.call_args.args == (sql,)
    assert execute.call_args.kwargs["max_rows"] == 20
    assert 0 < execute.call_args.kwargs["statement_timeout_ms"] <= 300


@pytest.mark.parametrize("include_unknown", [False, True])
def test_category_null_policy_is_a_generation_default(entry, execute, include_unknown):
    question = "每个商品品类的商品平均重量是多少克？"
    if include_unknown:
        question += "请把空品类单列一组。"
    sql = "SELECT product_category_name, AVG(product_weight_g) FROM products"
    if not include_unknown:
        sql += " WHERE product_category_name IS NOT NULL"
    sql += " GROUP BY product_category_name"
    query_model = model(submit(sql))

    result = loop.run_clarification(
        question, answer_callback=lambda _: None, sql_model=query_model,
        planning_limits=planning.PlanningLimits(), max_turns=1,
    )

    system, user = query_model.invoke.call_args.args[0]
    assert "products.product_category_name IS NOT NULL" in system.content
    assert "按用户指定的口径生成 SQL" in system.content
    assert question in user.content
    assert result.final_sql == sql
    execute.assert_called_once()
    assert execute.call_args.args == (sql,)


def test_first_generation_requests_date_for_daily_output(entry, execute):
    query_model = model(submit(
        "SELECT order_purchase_timestamp::date AS order_date, COUNT(*) "
        "FROM orders GROUP BY order_date"
    ))
    result = loop.run_clarification(
        "我在哪几天下过单，每天有多少笔订单？",
        answer_callback=lambda _: None, sql_model=query_model,
        planning_limits=planning.PlanningLimits(), max_turns=1,
    )

    instructions = query_model.invoke.call_args.args[0][0].content
    assert "按自然日展示结果时，日期列必须输出 PostgreSQL date" in instructions
    assert "DATE_TRUNC('day', ...)" in instructions
    assert "用户明确要求时间戳时按其要求输出" in instructions
    assert result.turns[0].execution_ok
    execute.assert_called_once()


def test_first_generation_preserves_category_labels_and_order(entry, execute):
    question = "工作日和周末分别有多少笔订单？请按工作日、周末的顺序列出。"
    failed = (
        "SELECT CASE WHEN EXTRACT(ISODOW FROM order_purchase_timestamp) >= 6 "
        "THEN 'weekend' ELSE 'weekday' END AS day_type, COUNT(*) "
        "FROM orders GROUP BY day_type "
        "ORDER BY CASE day_type WHEN 'weekday' THEN 1 ELSE 2 END"
    )
    sql = (
        "WITH classified AS ("
        "SELECT CASE WHEN EXTRACT(ISODOW FROM order_purchase_timestamp) >= 6 "
        "THEN '周末' ELSE '工作日' END AS day_type FROM orders) "
        "SELECT day_type, COUNT(*) FROM classified GROUP BY day_type "
        "ORDER BY CASE day_type WHEN '工作日' THEN 1 ELSE 2 END"
    )
    query_model = model(submit(failed), submit(sql))
    execute.side_effect = [
        sandbox.SandboxResult(ok=False, error_code="column_not_found"),
        sandbox.SandboxResult(ok=True, columns=["day_type", "count"]),
    ]

    result = loop.run_clarification(
        question, answer_callback=lambda _: None, sql_model=query_model,
        planning_limits=planning.PlanningLimits(), max_turns=1,
    )

    system, user = query_model.invoke.call_args_list[0].args[0]
    assert "结果中的分类值保留标签原文" in system.content
    assert "按题干指定的顺序输出" in system.content
    assert "只有用户明确要求翻译或映射时才改写分类值" in system.content
    assert question in user.content
    revision_prompt = query_model.invoke.call_args_list[1].args[0][-1].content
    assert "修复排序时同时检查结果中的分类值是否与题干标签原文一致" in revision_prompt
    assert "按题干指定的顺序输出" in revision_prompt
    assert "请恢复题干标签原文" in revision_prompt
    assert result.final_sql == sql
    assert [call.args[0] for call in execute.call_args_list] == [failed, sql]


def test_probe_revise_inspect_and_submit_reuses_result(entry, execute):
    original = "SELECT customer_city FROM customers"
    revised = "SELECT customer_state FROM customers"
    sql_model = model(
        tool("try_sql", sql=original), tool("sample_values", table="customers", column="customer_state"),
        tool("try_sql", sql=revised), tool("inspect_shape"), submit(revised),
    )
    result = run(sql_model)
    assert result.final_sql == revised
    assert result.turns[0].tokens["total_tokens"] == 400
    calls = execute.call_args_list
    assert len(calls) == 3
    assert calls[0].args == (original,) and calls[2].args == (revised,)
    assert 'FROM public."customers"' in calls[1].args[0]
    messages = [c.args[0][-1].content for c in sql_model.invoke.call_args_list]
    assert '"values": ["SP"]' in messages[2]
    assert '"type_oid": 25' in messages[-1]


def test_submit_earlier_validated_candidate(entry, execute):
    one = sandbox.SandboxResult(ok=True, columns=["one"])
    two = sandbox.SandboxResult(ok=True, columns=["two"])
    execute.side_effect = [one, two]
    result = run(model(tool("try_sql", sql="SELECT 1"), tool("try_sql", sql="SELECT 2"), submit("SELECT 1")))
    assert result.turns[0].execution is one
    assert execute.call_count == 2


def test_execution_error_can_be_revised_with_shared_cap(entry, execute):
    execute.side_effect = [
        sandbox.SandboxResult(ok=False, error_code="column_not_found", error_message="internal"),
        sandbox.SandboxResult(ok=True),
    ]
    sql_model = model(submit("SELECT missing FROM customers"), submit("SELECT 1"))
    assert run(sql_model).final_sql == "SELECT 1"
    prompt = sql_model.invoke.call_args.args[0][-1].content
    assert "column_not_found" in prompt and "internal" not in prompt


@pytest.mark.parametrize(("actions", "settings", "reason", "expected_calls"), [
    ([tool("sample_values", table="orders", column="x")], {}, "tool_column_not_allowed", 0),
    ([tool("schema", table="orders")] * 2, {}, "repeated_action", 0),
    ([tool("schema", table="orders")], {"max_steps": 1}, "step_budget", 0),
    ([tool("schema", table="orders"), submit("SELECT 1")], {"max_tool_calls": 1}, "tool_budget", 0),
    ([], {"max_tokens": 1}, "token_budget", 0),
    ([clarify("unknown")], {}, "invalid_clarification", 0),
])
def test_limits_and_failures(entry, execute, actions, settings, reason, expected_calls):
    result = run(model(*actions), planning.PlanningLimits(**settings))
    assert result.turns[0].error_code == f"planning_{reason}"
    assert result.terminated_reason == loop.TERM_DEGRADED
    assert execute.call_count == expected_calls


def test_timeout_and_fallback_to_validated_candidate(entry, execute):
    execute.side_effect = [sandbox.SandboxResult(ok=True), sandbox.SandboxResult(ok=False, error_code="timeout")]
    result = run(model(tool("try_sql", sql="SELECT 1"), submit("SELECT 2")))
    assert result.final_sql == "SELECT 1"
    assert result.turns[0].execution_ok
    assert execute.call_count == 2


def test_deadline_prevents_next_tool(entry, execute, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(planning.time, "monotonic", lambda: clock[0])
    sql_model = model(submit("SELECT 1"))
    next_response = sql_model.invoke.side_effect

    def slow_response(_):
        clock[0] = 1.1
        return next(next_response)

    sql_model.invoke.side_effect = slow_response
    result = run(sql_model, planning.PlanningLimits(timeout_s=1))
    assert result.turns[0].error_code == "planning_time_budget"
    execute.assert_not_called()


def test_missing_token_usage_stops_the_loop(entry, execute):
    query_model = Mock(invoke=Mock(return_value=SimpleNamespace(content=json.dumps(submit("SELECT 1")))))
    result = run(query_model)
    assert result.turns[0].error_code == "planning_token_usage_missing"
    execute.assert_not_called()


def build_test_graph(monkeypatch, query_model):
    first, resume = orchestration.run_first_turn, orchestration.continue_after_choice
    monkeypatch.setattr(orchestration, "run_first_turn", lambda *a, **kw: first(*a, sql_model=query_model, **kw))
    monkeypatch.setattr(orchestration, "continue_after_choice", lambda *a, **kw: resume(*a, sql_model=query_model, **kw))
    return orchestration.build_graph(InMemorySaver())


@pytest.mark.parametrize("max_steps", [1, 2])
def test_graph_clarification_resumes_with_remaining_budget(entry, execute, monkeypatch, max_steps):
    query_model = model(clarify(), submit("SELECT 1"))
    graph = build_test_graph(monkeypatch, query_model)
    config = {"configurable": {"thread_id": "planning"}}
    first = graph.invoke({
        "question": "销量", "planning_limits": planning.PlanningLimits(max_steps=max_steps).model_dump(),
    }, config)
    question = first["__interrupt__"][0].value
    assert question["slot"] == "sales_volume"
    assert first["first"]["planning_usage"]["steps"] == 1
    assert first["first"]["planning_usage"]["total_tokens"] == 80
    assert first["first"]["turn"]["planning"]["terminal"]["reason"] == "clarify"
    execute.assert_not_called()

    after = graph.invoke(Command(resume=question["options"][0]["id"]), config)["result"]
    assert entry.call_count == 1
    assert len(after["turns"]) == 2
    assert after["turns"][0]["planning"] == first["first"]["turn"]["planning"]
    assert after["turns"][1]["planning"]["terminal"]["budget"]["steps"] == max_steps
    if max_steps == 1:
        assert after["final_turn"] == 1 and after["terminated_reason"] == loop.TERM_DEGRADED
        assert after["turns"][1]["error_code"] == "planning_step_budget"
        execute.assert_not_called()
    else:
        assert after["final_sql"] == "SELECT 1" and after["final_turn"] == 2
        assert "澄清口径" in query_model.invoke.call_args.args[0][-1].content
        execute.assert_called_once()


def test_switch_off_uses_normal_generation(entry, execute, monkeypatch):
    from sqlmate.agent.generate import Generation

    generate = Mock(return_value=Generation("SELECT 1", "SELECT 1", 0))
    old_execute = Mock(return_value=sandbox.SandboxResult(ok=True))
    monkeypatch.setattr(loop, "generate_sql", generate)
    monkeypatch.setattr(loop, "execute_sql", old_execute)
    result = loop.run_clarification("客户数", answer_callback=lambda _: None)
    assert result.final_sql == "SELECT 1"
    generate.assert_called_once()
    old_execute.assert_called_once_with("SELECT 1")
    execute.assert_not_called()


def test_revision_budget_is_shared_across_clarification(entry, execute):
    sql_model = model(
        tool("try_sql", sql="SELECT 1"), tool("try_sql", sql="SELECT 2"), clarify(),
        tool("try_sql", sql="SELECT 3"), submit("SELECT 4"),
    )
    result = loop.run_clarification(
        "销量", answer_callback=lambda question: question.options[0].id,
        sql_model=sql_model, planning_limits=planning.PlanningLimits(max_revisions=1),
    )
    assert result.final_sql == "SELECT 3"
    assert [call.args[0] for call in execute.call_args_list] == ["SELECT 1", "SELECT 2", "SELECT 3"]
    assert result.final_turn == 2


def test_reported_tokens_count_against_next_call(entry, execute):
    query_model = model(tool("schema", table="customers"), submit("SELECT 1"))
    first = next(query_model.invoke.side_effect)
    first.usage_metadata["total_tokens"] = 47_500
    query_model.invoke.side_effect = [first]
    result = run(query_model)
    assert result.turns[0].error_code == "planning_token_budget"
    assert result.turns[0].tokens["total_tokens"] == 47_500
    query_model.invoke.assert_called_once()
    execute.assert_not_called()


def test_sandbox_pool_and_statement_share_deadline(monkeypatch):
    from unittest.mock import MagicMock

    clock = [100.0]
    monkeypatch.setattr(sandbox.time, "monotonic", lambda: clock[0])
    pool = MagicMock(timeout=5)
    monkeypatch.setattr(sandbox, "get_pool", lambda _: pool)
    session = pool.connection.return_value
    connection = session.__enter__.return_value
    cursor = connection.cursor.return_value.__enter__.return_value

    def acquire():
        clock[0] = 100.75
        return connection

    session.__enter__.side_effect = acquire
    result = sandbox.execute_sql("SELECT 1", deadline=101, statement_timeout_ms=5000)
    assert result.ok
    pool.connection.assert_called_once_with(timeout=1)
    assert cursor.execute.call_args_list[0].args[1] == ("250",)


def test_memory_entry_resumes_without_repeating_first_turn(entry, execute, monkeypatch):
    from sqlmate.web import app as web

    query_model = model(clarify(), submit("SELECT 1"))
    run_first, resume = web.run_first_turn, web.continue_after_choice
    monkeypatch.setattr(web, "run_first_turn", lambda q, **kw: run_first(q, sql_model=query_model, **kw))
    monkeypatch.setattr(web, "continue_after_choice", lambda *a, **kw: resume(*a, sql_model=query_model, **kw))
    monkeypatch.setattr(web, "store", web.SessionStore())
    monkeypatch.setattr(web, "settings", web.settings.model_copy(update={"planning_enabled": True}))
    charged = Mock()
    monkeypatch.setattr(web, "_consume_tokens", charged)
    session = web.store.ensure("memory")
    web.store.remember_question(session, "销量", None)
    first_events = "".join(web._ask_events(session, "test"))
    pending = web.store.pending(session)
    assert "event: clarification" in first_events
    assert pending is not None
    assert pending.first.planning_usage.total_tokens == 80

    events = "".join(web._answer_events(session, pending, pending.options[0]["id"], "test"))
    assert "event: result" in events and "SELECT 1" in events
    assert web.store.pending(session) is None
    assert entry.call_count == 1
    execute.assert_called_once()
    assert [call.args[1] for call in charged.call_args_list] == [80, 80]


@pytest.mark.parametrize(("status", "category"), [(429, "rate_limit"), (504, "timeout"), (500, "other")])
def test_planning_model_error_records_only_category(entry, execute, status, category):
    gateway_error = RuntimeError("secret response content")
    gateway_error.status_code = status
    wrapper = RuntimeError("secret outer message")
    wrapper.__cause__ = gateway_error
    query_model = Mock(invoke=Mock(side_effect=wrapper))
    turn = run(query_model).turns[0]
    assert turn.error_code == "planning_model_error"
    assert turn.planning["steps"][0]["model_error_category"] == category
    assert "secret" not in json.dumps(turn.planning)
    execute.assert_not_called()


def test_model_timeout_exception_is_classified_without_http_response():
    from httpx import ReadTimeout

    assert planning._model_error_category(ReadTimeout("sensitive endpoint")) == "timeout"


def test_timeout_inside_budget_remains_model_error(entry, execute):
    turn = run(Mock(invoke=Mock(side_effect=TimeoutError("gateway stalled")))).turns[0]
    assert turn.error_code == "planning_model_error"
    step = turn.planning["steps"][0]
    assert step["status"] == "model_error" and step["model_error_category"] == "timeout"
    execute.assert_not_called()


def test_timeout_at_exhausted_budget_counts_as_time_budget(entry, execute, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(planning.time, "monotonic", lambda: clock[0])

    def stalled(_):
        clock[0] = 45.5
        raise TimeoutError("gateway stalled")

    turn = run(Mock(invoke=Mock(side_effect=stalled))).turns[0]
    assert turn.error_code == "planning_time_budget"
    step = turn.planning["steps"][0]
    assert step["status"] == "budget_exhausted" and step["model_error_category"] == "timeout"
    execute.assert_not_called()


def test_planning_abstention_recovers_without_inventing_answer(entry, execute):
    query_model = model(clarify(), submit("SELECT 1"))
    result = loop.run_clarification(
        "按时间段统计订单", answer_callback=lambda _: None, sql_model=query_model,
        planning_limits=planning.PlanningLimits(max_steps=2),
    )
    assert result.final_turn == 2
    assert result.terminated_reason == loop.TERM_DEGRADED
    assert result.turns[1].answer is None
    assert result.turns[1].planning["terminal"]["budget"]["steps"] == 2
    prompt = query_model.invoke.call_args.args[0][-1].content
    assert "澄清口径" not in prompt and "本轮不再请求澄清" in prompt
    execute.assert_called_once()


def test_planning_abstention_keeps_validated_baseline(entry, execute):
    query_model = model(tool("try_sql", sql="SELECT 1"), clarify())
    result = loop.run_clarification(
        "销量", answer_callback=lambda _: None, sql_model=query_model,
        planning_limits=planning.PlanningLimits(),
    )
    assert result.final_turn == 1
    assert len(result.turns) == 1
    assert query_model.invoke.call_count == 2
    execute.assert_called_once()


@pytest.mark.parametrize("corrects", [True, False])
def test_repeated_failed_sql_gets_one_chance_without_reexecution(entry, execute, corrects):
    bad = "SELECT missing FROM customers"
    execute.side_effect = [
        sandbox.SandboxResult(ok=False, error_code="column_not_found"),
        sandbox.SandboxResult(ok=True),
    ]
    query_model = model(submit(bad), submit(bad), submit("SELECT 1" if corrects else bad))
    result = run(query_model)
    trace = result.turns[0].planning
    assert trace["steps"][1]["status"] == "repeated_failed_candidate"
    assert trace["steps"][1]["tool"]["dispatched"] is False
    assert "repeated_failed_candidate" in query_model.invoke.call_args.args[0][-1].content
    assert [call.args[0] for call in execute.call_args_list] == ([bad, "SELECT 1"] if corrects else [bad])
    assert trace["terminal"]["reason"] == ("submitted" if corrects else "repeated_action")


def test_missing_column_guides_order_alias_repair_without_raw_error(entry, execute):
    prefix = (
        "SELECT CASE WHEN order_delivered_customer_date::date "
        "< order_estimated_delivery_date::date THEN '提前' "
        "WHEN order_delivered_customer_date::date = order_estimated_delivery_date::date "
        "THEN '准时' ELSE '晚到' END AS arrival_category, COUNT(*) AS order_count "
        "FROM orders WHERE order_delivered_customer_date IS NOT NULL "
        "AND order_estimated_delivery_date IS NOT NULL GROUP BY arrival_category"
    )
    order = " ORDER BY CASE arrival_category WHEN '提前' THEN 1 WHEN '准时' THEN 2 ELSE 3 END"
    failed = prefix + order
    corrected = f"WITH totals AS ({prefix}) SELECT arrival_category, order_count FROM totals" + order
    execute.side_effect = [
        sandbox.SandboxResult(ok=False, error_code="column_not_found", error_message="private raw error"),
        sandbox.SandboxResult(ok=True, columns=["arrival_category", "order_count"], rows=[("提前", 1)], row_count=1),
    ]
    query_model = model(submit(failed), submit(corrected))
    responses = query_model.invoke.side_effect

    def respond(messages):
        response = next(responses)
        if query_model.invoke.call_count == 1:
            instructions = messages[0].content
            assert "只能单独作为 ORDER BY 排序项" in instructions
            assert "不能嵌入 CASE、函数调用" in instructions
            assert "子查询或 CTE" in instructions
            assert "column_not_found" not in messages[-1].content
        else:
            prompt = messages[-1].content
            assert "不能用在 ORDER BY 的 CASE" in prompt
            assert "子查询或 CTE" in prompt
            assert "private raw error" not in prompt
        return response

    query_model.invoke.side_effect = respond
    result = run(query_model)
    assert result.final_sql == corrected
    assert result.turns[0].execution_ok
    assert [call.args[0] for call in execute.call_args_list] == [failed, corrected]
