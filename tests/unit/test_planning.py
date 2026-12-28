import json
from threading import Event
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError
from langgraph.types import Command

from sqlmate.agent.planning import loop as planning
from sqlmate.agent.planning import fallback as planning_fallback
from sqlmate.agent.planning import retry as planning_retry
from sqlmate.agent.planning.output_labels import output_label_feedback, required_output_labels
from sqlmate.agent.clarify import loop
from sqlmate.agent.clarify.detect import DetectionResult
from sqlmate.evaluation.adjudication.compare import compare_result_sets
from sqlmate.execution import sandbox
from sqlmate.execution.sandbox import execute_sql as sandbox_execute_sql
from sqlmate.orchestration import graph as orchestration
from sqlmate.settings import Settings


def tool(name, **arguments):
    return {"action": "tool", "name": name, "arguments": arguments}


def submit(sql):
    return {"action": "submit", "sql": sql}


def clarify(slot="sales_volume"):
    return {"action": "clarify", "slot": slot}


def model(*actions):
    return Mock(invoke=Mock(side_effect=[response(action) for action in actions]))


def response(action):
    return SimpleNamespace(
        content=action if isinstance(action, str) else json.dumps(action),
        usage_metadata={"input_tokens": 64, "output_tokens": 16, "total_tokens": 80},
    )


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
    detected = Mock(return_value=DetectionResult(slot=None))
    monkeypatch.setattr(loop, "detect_ambiguity", detected)
    return detected


def run(query_model, limits=None, *, max_turns=1):
    return loop.run_clarification(
        "找出客户州", answer_callback=lambda _: "by_orders", sql_model=query_model,
        planning_limits=limits or planning.PlanningLimits(), max_turns=max_turns,
        statement_timeout_ms=300, max_rows=20,
    )


def gateway_error(status, headers=None):
    error = RuntimeError("private gateway body")
    error.status_code = status
    error.response = SimpleNamespace(headers=headers or {})
    return error


@pytest.fixture
def retry_clock(monkeypatch):
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    waits = Mock(side_effect=sleep)
    monkeypatch.setattr(planning.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(planning_retry.time, "sleep", waits)
    monkeypatch.setattr(planning_retry, "random", lambda: 0)
    return now, waits


def test_retry_success_reuses_config_and_caps_each_request(entry, execute, monkeypatch, retry_clock):
    now, waits = retry_clock
    settings = Settings(_env_file=None, llm_timeout=5, llm_max_retries=2)

    def invoke(_):
        if gateway.invoke.call_count == 1:
            now[0] += 4
            raise gateway_error(429, {"retry-after": "1"})
        if gateway.invoke.call_count == 2:
            now[0] += 4.5
            raise gateway_error(503)
        return response(submit("SELECT 1"))

    gateway = Mock(invoke=Mock(side_effect=invoke))
    factory = Mock(return_value=gateway)
    monkeypatch.setattr(planning, "get_settings", lambda: settings)
    monkeypatch.setattr(planning, "create_chat_model", factory)
    result = run(None, planning.PlanningLimits(timeout_s=18))
    trace = result.turns[0].planning
    requests = trace["steps"][0]["model_requests"]
    assert result.final_sql == "SELECT 1" and result.turns[0].execution_ok
    assert trace["terminal"]["budget"]["steps"] == 1
    assert result.turns[0].tokens["total_tokens"] == 80
    assert [call.args[0] for call in waits.call_args_list] == [1, 1]
    assert [call.kwargs["settings"].llm_timeout for call in factory.call_args_list] == pytest.approx([5, 5, 1.5])
    assert [call.kwargs["settings"].llm_max_retries for call in factory.call_args_list] == [0, 0, 0]
    assert [request["status"] for request in requests] == ["error", "error", "ok"]
    assert [request["timeout_s"] for request in requests] == pytest.approx([5, 5, 1.5])
    assert planning.planning_runtime_config(settings)["model_call"]["max_retries"] == 2
    execute.assert_called_once()


def test_attempt_timeout_can_retry_before_planning_cutoff(entry, execute, monkeypatch, retry_clock):
    now, waits = retry_clock
    settings = Settings(_env_file=None, llm_timeout=3, llm_max_retries=1)
    monkeypatch.setattr(planning, "get_settings", lambda: settings)

    def invoke(_):
        if gateway.invoke.call_count == 1:
            now[0] = 3.1
            return response(submit("SELECT 999"))
        return response(submit("SELECT 1"))

    gateway = Mock(invoke=Mock(side_effect=invoke))
    result = run(gateway)
    requests = result.turns[0].planning["steps"][0]["model_requests"]
    assert requests[0]["error_category"] == "timeout"
    assert requests[1]["status"] == "ok"
    assert result.final_sql == "SELECT 1"
    waits.assert_called_once_with(0.5)
    execute.assert_called_once()


@pytest.mark.parametrize(("status", "headers", "max_retries", "expected_calls"), [
    (503, {}, 2, 3),
    (429, {}, 0, 1),
    (400, {}, 3, 1),
    (503, {"x-should-retry": "false"}, 3, 1),
])
def test_gateway_failures_respect_retry_limit_and_policy(
    entry, execute, monkeypatch, retry_clock, status, headers, max_retries, expected_calls,
):
    _, waits = retry_clock
    settings = Settings(_env_file=None, llm_max_retries=max_retries)
    monkeypatch.setattr(planning, "get_settings", lambda: settings)
    gateway = Mock(invoke=Mock(side_effect=gateway_error(status, headers)))
    trace = planning.PlanningTrace()
    result = planning.plan_query(
        "客户数", limits=planning.PlanningLimits(), usage=planning.PlanningUsage(), model=gateway,
        statement_timeout_ms=300, max_rows=20, trace=trace,
    )
    assert result.reason == "model_error"
    assert gateway.invoke.call_count == expected_calls
    assert len(trace.steps[0]["model_requests"]) == expected_calls
    assert waits.call_count == expected_calls - 1
    assert "private gateway body" not in json.dumps(trace.steps)
    execute.assert_not_called()


def test_retry_after_larger_than_remaining_skips_backoff_and_uses_fallback(entry, execute, monkeypatch, retry_clock):
    now, waits = retry_clock

    def limited(_):
        now[0] = 29
        raise gateway_error(429, {"retry-after-ms": "1500"})

    settings = Settings(_env_file=None, llm_timeout=60, llm_max_retries=3)
    monkeypatch.setattr(planning, "get_settings", lambda: settings)
    gateway = Mock(invoke=Mock(side_effect=limited))
    monkeypatch.setattr(planning, "create_chat_model", Mock(return_value=gateway))
    monkeypatch.setattr(planning_fallback, "create_chat_model", Mock(return_value=model("SELECT 1")))
    result = run(None)
    trace = result.turns[0].planning
    assert trace["terminal"]["reason"] == "model_error"
    assert trace["steps"][0]["model_requests"][0]["retry_stop"] == "insufficient_planning_budget"
    assert trace["fallback"]["available_s"] == 16
    assert result.final_sql == "SELECT 1"
    waits.assert_not_called()
    gateway.invoke.assert_called_once()
    execute.assert_called_once()


def test_stalled_planning_request_cannot_use_reserved_fallback_time(entry, execute, monkeypatch):
    entered, release, finished = Event(), Event(), Event()

    def stalled(_):
        entered.set()
        release.wait(2)
        finished.set()
        return response(submit("SELECT 999"))

    gateway = Mock(invoke=Mock(side_effect=stalled))
    monkeypatch.setattr(planning, "create_chat_model", Mock(return_value=gateway))
    monkeypatch.setattr(planning_fallback, "create_chat_model", Mock(return_value=model("SELECT 1")))
    try:
        result = run(None, planning.PlanningLimits(timeout_s=0.6))
        assert entered.is_set() and not finished.is_set()
        trace = result.turns[0].planning
        assert trace["terminal"]["reason"] == "time_budget"
        assert trace["fallback"]["available_s"] == pytest.approx(0.2, abs=0.06)
        assert result.final_sql == "SELECT 1"
    finally:
        release.set()
    assert finished.wait(1)
    gateway.invoke.assert_called_once()
    assert execute.call_args.args == ("SELECT 1",)


def test_injected_openai_model_uses_single_sdk_attempt_per_planning_request(entry, execute, monkeypatch, retry_clock):
    import httpx
    from langchain_openai import ChatOpenAI

    _, waits = retry_clock
    request_retry_counts = []

    def respond(request):
        request_retry_counts.append(request.headers["x-stainless-retry-count"])
        if len(request_retry_counts) == 1:
            return httpx.Response(503, json={"error": {"message": "gateway unavailable"}})
        return httpx.Response(200, json={
            "id": "mock-response", "object": "chat.completion", "created": 0, "model": "test-model",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": json.dumps(submit("SELECT 1"))}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
        })

    settings = Settings(_env_file=None, llm_max_retries=1)
    monkeypatch.setattr(planning, "get_settings", lambda: settings)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        injected = ChatOpenAI(model="test-model", api_key="test-key", base_url="https://test.invalid/v1",
                              http_client=client, max_retries=3)
        result = run(injected)
        assert injected.root_client.max_retries == 3
    assert result.final_sql == "SELECT 1"
    assert request_retry_counts == ["0", "0"]
    waits.assert_called_once_with(0.5)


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


@pytest.mark.parametrize(("question", "sql", "sample_needed"), [
    (
        "列出平台累计销量最高的 10 款玩具的商品编号和销量。",
        "SELECT i.product_id, COUNT(*) FROM order_items i JOIN products p USING (product_id) "
        "JOIN product_category_translation t USING (product_category_name) "
        "WHERE t.product_category_name_english = 'toys' GROUP BY i.product_id ORDER BY COUNT(*) DESC LIMIT 10",
        False,
    ),
    (
        "2018 年 8 月下单的订单数是多少？",
        "SELECT COUNT(*) FROM orders WHERE order_purchase_timestamp >= '2018-08-01' "
        "AND order_purchase_timestamp < '2018-09-01'",
        False,
    ),
    (
        "支付方式为未定义的记录有多少条？",
        "SELECT COUNT(*) FROM order_payments WHERE payment_type = 'not_defined'",
        True,
    ),
])
def test_first_generation_requests_evidence_only_for_unresolved_enums(entry, execute, question, sql, sample_needed):
    sample = tool("sample_values", table="order_payments", column="payment_type")
    query_model = model(sample, submit(sql)) if sample_needed else model(submit(sql))
    if sample_needed:
        execute.side_effect = [
            sandbox.SandboxResult(ok=True, columns=["left"], rows=[("not_defined",)], row_count=1),
            execute.return_value,
        ]

    result = loop.run_clarification(
        question, answer_callback=lambda _: None, sql_model=query_model,
        planning_limits=planning.PlanningLimits(), max_turns=1,
    )

    system, user = query_model.invoke.call_args_list[0].args[0]
    assert question in user.content
    assert "表列和筛选值已明确时，直接提交即可" in system.content
    assert "用 product_category_translation 将英文品类名映射到葡语键" in system.content
    assert "仅当筛选所需的枚举值缺少可用映射" in system.content
    turn = result.turns[0]
    assert result.final_sql == sql
    assert turn.planning["terminal"]["budget"]["revisions"] == 0
    assert turn.planning["terminal"]["reason"] == "submitted"
    steps = turn.planning["steps"]
    assert [step["tool"]["name"] for step in steps] == (["sample_values", "try_sql"] if sample_needed else ["try_sql"])
    assert steps[-1]["action"] == "submit"
    if sample_needed:
        assert '"values": ["not_defined"]' in query_model.invoke.call_args.args[0][-1].content
    assert execute.call_count == len(steps)
    assert execute.call_args.args == (sql,)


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
    assert "按品类分组统计时，按品类字段来源类型处理空品类" in system.content
    assert "默认用 products.product_category_name IS NOT NULL 过滤" in system.content
    assert "英文翻译品类" in system.content and "葡语原始品类" in system.content
    assert "用 INNER JOIN product_category_translation" in system.content
    assert "product_category_name_english IS NOT NULL" in system.content
    assert "按用户指定的口径生成 SQL" in system.content
    assert question in user.content
    assert result.final_sql == sql
    assert execute.call_count == (1 if include_unknown else 2)
    assert execute.call_args.args == (sql,)
    trace = result.turns[0].planning
    if include_unknown:
        assert "probe_plan" not in trace
    else:
        assert trace["probe_plan"]["rule_ids"] == ("category_null_policy",)
        assert trace["steps"][0]["tool"]["arguments"]["column"] == "product_category_name"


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
    assert "只有题干要求按天或按日期展示时，日期列才输出 PostgreSQL date" in instructions
    assert "按月、季、年聚合时保留 DATE_TRUNC 原生的 timestamp 结果" in instructions
    assert "用户明确要求时间戳时按其要求输出" in instructions
    assert result.turns[0].execution_ok
    assert execute.call_count == 2
    assert '"order_purchase_timestamp"' in execute.call_args_list[0].args[0]


def test_required_probes_run_in_order_before_first_model_call(entry, execute):
    sql = "SELECT 1"
    execute.side_effect = [
        sandbox.SandboxResult(ok=True, rows=[("sample-category",)], row_count=1),
        sandbox.SandboxResult(ok=True, rows=[("2018-01-01 08:30:00",)], row_count=1),
        execute.return_value,
    ]

    def decide(messages):
        assert execute.call_count == 2
        assert '"values": ["sample-category"]' in messages[-1].content
        assert '"values": ["2018-01-01 08:30:00"]' in messages[-1].content
        return response(submit(sql))

    result = loop.run_clarification(
        "按月统计各品类的订单数。", answer_callback=lambda _: None,
        sql_model=Mock(invoke=Mock(side_effect=decide)),
        planning_limits=planning.PlanningLimits(max_steps=1, max_tool_calls=3), max_turns=1,
    )
    trace = result.turns[0].planning
    assert result.final_sql == sql
    assert [step["step"] for step in trace["steps"]] == [1, 2, 3]
    assert [step["source"] for step in trace["steps"][:2]] == ["required_probe", "required_probe"]
    assert [step["tool"]["arguments"]["column"] for step in trace["steps"][:2]] == [
        "product_category_name", "order_purchase_timestamp",
    ]
    assert trace["terminal"]["selected_step"] == 3
    assert trace["terminal"]["budget"]["tool_calls"] == 3
    assert trace["terminal"]["budget"]["steps"] == 1
    assert "sample-category" not in json.dumps(trace)


@pytest.mark.parametrize("tool_budget", [1, 8])
def test_unfinished_required_probe_plan_stops_before_planning_model(execute, tool_budget):
    if tool_budget == 8:
        execute.return_value = sandbox.SandboxResult(ok=False, error_code="timeout")
    query_model = Mock()
    usage = planning.PlanningUsage()
    outcome = planning.plan_query(
        "按月统计各品类的订单数。", model=query_model, usage=usage,
        limits=planning.PlanningLimits(max_tool_calls=tool_budget), statement_timeout_ms=300, max_rows=20,
    )
    assert outcome.reason == ("tool_budget" if tool_budget == 1 else "tool_timeout")
    assert usage.tool_calls == 1
    execute.assert_called_once()
    query_model.invoke.assert_not_called()


def test_required_probe_cap_applies_across_clarification_turns(execute):
    question = "按月统计各品类的下单、签收订单数。"
    usage = planning.PlanningUsage()
    kwargs = {"limits": planning.PlanningLimits(), "usage": usage,
              "statement_timeout_ms": 300, "max_rows": 20}
    first = planning.plan_query(
        question, model=model(clarify("null_policy")), allow_clarification=True, **kwargs,
    )
    assert first.slot == "null_policy"
    assert execute.call_count == 3

    query_model = Mock()
    second = planning.plan_query(
        question, clarification="包含空品类，并统计预计送达的订单数。", model=query_model, **kwargs,
    )
    assert second.reason == "probe_budget"
    assert execute.call_count == 3
    query_model.invoke.assert_not_called()


@pytest.mark.parametrize("probe_wrong_labels", [False, True])
def test_first_generation_preserves_category_labels_and_order(entry, execute, probe_wrong_labels):
    question = "周一到周五为工作日，周六和周日为周末。请按工作日、周末的顺序列出订单数。"
    predicate = "WHERE order_status IN ('shipped', 'delivered')"
    projection = (
        "SELECT CASE WHEN EXTRACT(ISODOW FROM order_purchase_timestamp) >= 6 "
        "THEN 'weekend' ELSE 'weekday' END AS day_type, COUNT(*) "
        f"FROM orders {predicate} GROUP BY day_type "
    )
    failed = projection + "ORDER BY CASE day_type WHEN 'weekday' THEN 1 ELSE 2 END"
    wrong_labels = projection + "ORDER BY day_type"
    sql = (
        "WITH classified AS ("
        "SELECT CASE WHEN EXTRACT(ISODOW FROM order_purchase_timestamp) >= 6 "
        f"THEN '周末' ELSE '工作日' END AS day_type FROM orders {predicate}) "
        "SELECT day_type, COUNT(*) FROM classified GROUP BY day_type "
        "ORDER BY CASE day_type WHEN '工作日' THEN 1 ELSE 2 END"
    )
    candidate = tool("try_sql", sql=wrong_labels) if probe_wrong_labels else submit(wrong_labels)
    query_model = model(submit(failed), candidate, submit(sql))
    execute.side_effect = [
        sandbox.SandboxResult(ok=False, error_code="column_not_found"),
        sandbox.SandboxResult(ok=True, row_count=2, columns=["day_type", "count"], rows=[("weekday", 3), ("weekend", 1)]),
        sandbox.SandboxResult(ok=True, row_count=2, columns=["day_type", "count"], rows=[("工作日", 3), ("周末", 1)]),
    ]

    result = loop.run_clarification(
        question, answer_callback=lambda _: None, sql_model=query_model,
        planning_limits=planning.PlanningLimits(), max_turns=1,
    )

    system, user = query_model.invoke.call_args_list[0].args[0]
    assert "结果中的分类值严格保留标签原文" in system.content
    assert "不得自行改写或翻译" in system.content
    assert "按题干指定的顺序输出" in system.content
    assert "只有用户明确要求翻译或映射时才改写分类值" in system.content
    assert question in user.content
    revision_prompt = query_model.invoke.call_args_list[1].args[0][-1].content
    assert "修复排序时同时检查结果中的分类值是否与题干标签原文一致" in revision_prompt
    assert "按题干指定的顺序输出" in revision_prompt
    assert "请恢复题干标签原文" in revision_prompt
    assert "检查输出别名 day_type" in revision_prompt
    label_prompt = query_model.invoke.call_args_list[2].args[0][-1].content
    assert "最终分类列输出了题干未指定的标签：weekday、weekend" in label_prompt
    assert "分类标签：工作日、周末" in label_prompt
    assert "保留分类条件和 WHERE 枚举值" in label_prompt
    turn = result.turns[0]
    steps = turn.planning["steps"]
    assert [step.get("repair_hint_kind") for step in steps] == ["order_alias", "output_label_mismatch", None]
    assert steps[1]["status"] == "output_label_mismatch" and steps[1]["tool"]["status"] == "ok"
    assert turn.planning["terminal"]["budget"]["revisions"] == 2
    assert compare_result_sets(["day_type", "count"], [("工作日", 3), ("周末", 1)],
                               turn.execution.columns, turn.execution.rows).equal
    assert result.final_sql == sql
    assert [call.args[0] for call in execute.call_args_list] == [failed, wrong_labels, sql]


@pytest.mark.parametrize(("sql", "rejected"), [
    ("SELECT q.bucket FROM (SELECT CASE WHEN x THEN 'low' ELSE 'high' END AS label FROM t) q(bucket)", True),
    ("WITH c AS (SELECT CASE WHEN x THEN 'low' ELSE 'high' END AS label FROM t) SELECT label FROM c", True),
    ("WITH c AS (SELECT CASE WHEN x THEN 'low' ELSE 'high' END AS label, id FROM t) SELECT id FROM c", False),
    ("SELECT CASE WHEN x THEN '低' ELSE '高' END FROM t WHERE status IN ('low', 'high')", False),
    ("SELECT id FROM t WHERE CASE WHEN x THEN 'low' ELSE 'high' END = 'low'", False),
    ("SELECT CASE WHEN x THEN '低' ELSE NULL END FROM t", False),
])
def test_output_label_validation_checks_only_final_projected_cases(sql, rejected):
    labels = required_output_labels("分类标签为低、高。请输出各等级的数量。")
    assert labels == ("低", "高")
    assert bool(output_label_feedback(sql, labels)) is rejected


def test_output_column_order_alone_does_not_supply_category_labels():
    assert required_output_labels("请按州、城市的顺序输出两列。") == ()


def test_planning_fallback_checks_labels_before_selection(entry, execute):
    question = "分类标签为低、高。请输出每笔订单的金额级别。"
    wrong = "SELECT CASE WHEN price < 100 THEN 'low' ELSE 'high' END FROM order_items"
    corrected = "SELECT CASE WHEN price < 100 THEN '低' ELSE '高' END FROM order_items"
    query_model = model({"action": "invalid"}, wrong, corrected)

    result = loop.run_clarification(
        question, answer_callback=lambda _: None, sql_model=query_model,
        planning_limits=planning.PlanningLimits(), max_turns=1,
    )

    fallback = result.turns[0].planning["fallback"]
    assert [attempt["error_code"] for attempt in fallback["attempts"]] == ["output_label_mismatch", None]
    assert fallback["repair_count"] == 1
    assert result.final_sql == corrected
    assert "保留分类条件和 WHERE 枚举值" in query_model.invoke.call_args.args[0][-1].content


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


@pytest.mark.parametrize(("failed", "hint_kind"), [
    ("SELECT missing FROM customers", "unclassified"),
    (
        "SELECT t.product_category_name_english FROM products AS p "
        "JOIN product_category_translation AS t USING (product_category_name) "
        "WHERE p.product_category_name_english IS NOT NULL",
        "qualified_column",
    ),
    (
        "WITH products AS (SELECT customer_state FROM customers) "
        "SELECT p.customer_state, missing FROM products AS p",
        "unclassified",
    ),
    ("SELECT 1 AS n, missing FROM customers ORDER BY n", "unclassified"),
    (
        "SELECT 'SP' AS customer_state, missing FROM customers "
        "ORDER BY COALESCE(customer_state, 'SP')",
        "unclassified",
    ),
])
def test_execution_error_can_be_revised_with_shared_cap(entry, execute, failed, hint_kind):
    execute.side_effect = [
        sandbox.SandboxResult(ok=False, error_code="column_not_found", error_message="internal"),
        sandbox.SandboxResult(ok=True),
    ]
    sql_model = model(submit(failed), submit("SELECT 1"))
    result = run(sql_model)
    assert result.final_sql == "SELECT 1"
    trace = result.turns[0].planning
    assert trace["steps"][0]["repair_hint_kind"] == hint_kind
    assert trace["terminal"]["budget"]["revisions"] == 1
    prompt = sql_model.invoke.call_args.args[0][-1].content
    assert "column_not_found" in prompt and "internal" not in prompt
    assert "检查 ORDER BY 表达式的作用域" not in prompt
    if hint_kind == "qualified_column":
        assert "表别名下没有该列" in prompt
        assert "检查 p.product_category_name_english" in prompt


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
    assert "fallback" not in result.turns[0].planning
    assert execute.call_count == 2


def test_no_candidate_uses_reserved_time_for_baseline_and_m3(entry, execute, monkeypatch):
    from scripts.evaluate_planning_pair import trace_cost
    from sqlmate.evaluation.clarify.clarify_eval import clarify_result_to_eval_item
    from sqlmate.evaluation.dataset.dataset import EvalSample
    from sqlmate.evaluation.records import to_record
    from sqlmate.settings import Settings

    clock = [100.0]
    monkeypatch.setattr(planning.time, "monotonic", lambda: clock[0])

    def timeout(_):
        clock[0] = 130.1
        raise TimeoutError("planning slice expired")

    failed_sql, fixed_sql = 'SELECT "unterminated', "SELECT 1"
    planner = Mock(return_value=Mock(invoke=timeout))
    baseline = model(failed_sql, fixed_sql)
    factory = Mock(return_value=baseline)
    settings = Settings(_env_file=None, llm_timeout=60, llm_max_retries=3)
    monkeypatch.setattr(planning, "create_chat_model", planner)
    monkeypatch.setattr(planning, "get_settings", lambda: settings)
    monkeypatch.setattr(planning_fallback, "create_chat_model", factory)
    monkeypatch.setattr(planning_fallback, "get_settings", lambda: settings)
    good = execute.return_value
    execute.side_effect = [sandbox_execute_sql(failed_sql), good]
    result = run(None)
    turn = result.turns[0]
    trace = turn.planning
    fallback = trace["fallback"]
    assert turn.sql == fixed_sql and turn.execution_ok
    assert trace["terminal"]["reason"] == "time_budget"
    assert trace["terminal"]["selection"] == "baseline_fallback"
    assert fallback["available_s"] == pytest.approx(14.9)
    assert fallback["selected_attempt"] == 2 and fallback["stop_reason"] == "recovered"
    assert [attempt["sql"] for attempt in fallback["attempts"]] == [failed_sql, fixed_sql]
    assert fallback["attempts"][0]["error_code"] == "syntax_error"
    assert "### SQL 执行错误修复" in baseline.invoke.call_args.args[0][-1].content
    assert turn.tokens["total_tokens"] == 160
    assert [call.kwargs["deadline"] for call in execute.call_args_list] == [145.0, 145.0]
    assert planner.call_args.kwargs["settings"].llm_timeout == pytest.approx(30.0)
    assert planner.call_args.kwargs["settings"].llm_max_retries == 0
    assert [call.kwargs["settings"].llm_max_retries for call in factory.call_args_list] == [3, 3]
    assert factory.call_args.kwargs["settings"].llm_timeout == pytest.approx(14.9)
    assert result.to_dict()["turns"][0]["planning"] == trace

    sample = EvalSample(id="clear_001", question=result.question, gold_sql="SELECT 9",
                        category="clear", difficulty="simple", split="dev")
    item = clarify_result_to_eval_item(sample, good, result, execute=lambda _: pytest.fail("重复执行 SQL"))
    record = to_record(1, sample, item)
    assert record["final"]["ex"] and record["final"]["sql"] == fixed_sql
    assert trace_cost(record)["model_tokens"] == 160


def test_fallback_keeps_m2_answer_in_both_generation_and_repair(entry, execute):
    entry.return_value = DetectionResult(slot="sales_volume", divergent=True)
    query_model = model({"action": "invalid"}, {"action": "invalid"}, "SELECT 99", "SELECT 1")
    execute.side_effect = [sandbox.SandboxResult(ok=False, error_code="syntax_error"), execute.return_value]
    answer = Mock(return_value="order_count")
    result = loop.run_clarification(
        "销量", answer_callback=answer, sql_model=query_model, planning_limits=planning.PlanningLimits(),
    )
    answer.assert_called_once()
    assert result.final_turn == 2 and result.final_sql == "SELECT 1"
    assert result.terminated_reason == loop.TERM_CLARIFIED
    assert "fallback" not in result.turns[0].planning
    calls = query_model.invoke.call_args_list
    assert len(calls) == 4
    for call in calls[-2:]:
        assert "澄清口径" in call.args[0][-1].content


def test_fallback_m3_respects_revisions_already_used_by_planner(entry, execute):
    execute.return_value = sandbox.SandboxResult(ok=False, error_code="syntax_error", error_message="private diagnostic")
    query_model = model(submit("SELECT 1"), submit("SELECT 2"), {"action": "invalid"}, "SELECT 3")
    result = run(query_model, planning.PlanningLimits(max_revisions=1))
    trace = result.turns[0].planning
    assert trace["terminal"]["budget"]["revisions"] == 1
    assert trace["fallback"]["repair_count"] == 0
    assert not result.turns[0].execution_ok and result.final_sql == "SELECT 3"
    assert result.turns[0].execution.error_message is None
    assert [call.args[0] for call in execute.call_args_list] == ["SELECT 1", "SELECT 2", "SELECT 3"]


def test_fallback_deadline_discards_late_model_reply(entry, execute):
    entered, release, finished = Event(), Event(), Event()

    def slow_reply(_):
        entered.set()
        release.wait(2)
        finished.set()
        return response("SELECT 1")

    query_model = Mock()

    def invoke(messages):
        if query_model.invoke.call_count == 1:
            return response({"action": "invalid"})
        return slow_reply(messages)

    query_model.invoke.side_effect = invoke
    started = perf_counter()
    try:
        result = run(query_model, planning.PlanningLimits(timeout_s=0.2))
        assert perf_counter() - started < 1
        assert entered.is_set() and not finished.is_set()
        fallback = result.turns[0].planning["fallback"]
        assert fallback["stop_reason"] == "time_budget" and fallback["selected_attempt"] is None
        assert fallback["attempts"][0]["error_code"] == planning_fallback.FALLBACK_TIMEOUT
        assert not result.turns[0].execution_ok
    finally:
        release.set()
    assert finished.wait(1)
    execute.assert_not_called()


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
    query_model = Mock(invoke=Mock(side_effect=[SimpleNamespace(content=json.dumps(submit("SELECT 1")))]))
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
    query_model = model(clarify(), "SELECT 1" if max_steps == 1 else submit("SELECT 1"))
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
    assert after["final_sql"] == "SELECT 1" and after["final_turn"] == 2
    assert "澄清口径" in query_model.invoke.call_args.args[0][-1].content
    assert ("fallback" in after["turns"][1]["planning"]) == (max_steps == 1)
    if max_steps == 1:
        assert after["turns"][1]["planning"]["terminal"]["reason"] == "step_budget"
    execute.assert_called_once()


def test_graph_resume_skips_confirmed_and_previously_executed_probes(entry, execute, monkeypatch):
    query_model = model(clarify("null_policy"), submit("SELECT 1"))
    graph = build_test_graph(monkeypatch, query_model)
    config = {"configurable": {"thread_id": "required-probes"}}
    first = graph.invoke({
        "question": "按月统计各品类的订单数。",
        "planning_limits": planning.PlanningLimits().model_dump(),
    }, config)
    assert first["__interrupt__"][0].value["slot"] == "null_policy"
    assert execute.call_count == 2

    after = graph.invoke(Command(resume="include_unknown"), config)["result"]
    assert after["final_turn"] == 2
    second = after["turns"][1]["planning"]
    assert len(second["steps"]) == 1
    assert second["terminal"]["selected_step"] == 4
    assert second["terminal"]["budget"]["tool_calls"] == 3
    assert tuple(second["probe_plan"]["rule_ids"]) == ("order_activity_date",)
    _, prompt = query_model.invoke.call_args.args[0]
    assert "observed_in_previous_turn" in prompt.content
    assert '"column": "product_category_name"' not in prompt.content
    assert execute.call_count == 3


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
    assert len(result.turns[0].planning["steps"]) == 1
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
def test_planning_model_error_records_only_category(entry, execute, status, category, retry_clock):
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

    assert planning_retry.model_error_category(ReadTimeout("sensitive endpoint")) == "timeout"


def test_timeout_inside_budget_remains_model_error(entry, execute, retry_clock):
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
    assert "repeated_failed_candidate" in query_model.invoke.call_args_list[2].args[0][-1].content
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


def test_planning_limits_is_frozen():
    with pytest.raises(ValidationError):
        planning.PlanningLimits().max_steps = 99


def test_retry_delay_jitter_multiplies_backoff(monkeypatch):
    """退避抖动是乘性系数，不是除数。"""
    monkeypatch.setattr(planning_retry, "random", lambda: 0.5)
    assert planning_retry._retry_delay(gateway_error(503), 0) == pytest.approx(0.4375)


def test_invoke_with_retries_records_timeout_to_six_decimals(monkeypatch):
    monkeypatch.setattr(planning_retry.time, "monotonic", lambda: 100.0)
    attempts: list[dict] = []
    result = planning_retry.invoke_with_retries(
        lambda request_deadline: "ok",
        deadline=101.0000003, timeout_s=10.0, max_retries=0, attempts=attempts,
    )
    assert result == "ok"
    assert attempts == [{"timeout_s": 1.0, "status": "ok"}]


def test_required_probe_exception_stops_with_tool_error(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(sandbox, "execute_sql", boom)
    query_model = Mock()
    outcome = planning.plan_query(
        "按月统计各品类的订单数。", model=query_model,
        usage=planning.PlanningUsage(), limits=planning.PlanningLimits(),
        statement_timeout_ms=300, max_rows=20,
    )
    assert outcome.reason == "tool_error"
    query_model.invoke.assert_not_called()


def test_required_probe_elapsed_rounded_to_six_decimals(monkeypatch):
    """探针工具耗时按 6 位小数记录，而非 7 位。"""
    clock = [100.0]
    monkeypatch.setattr(planning.time, "monotonic", lambda: clock[0])

    def db(*args, **kwargs):
        clock[0] = 100.0000003
        return sandbox.SandboxResult(ok=True, rows=[("sample-category",)], row_count=1)

    monkeypatch.setattr(sandbox, "execute_sql", db)
    trace = planning.PlanningTrace()
    planning.plan_query(
        "按月统计各品类的订单数。", model=Mock(),
        usage=planning.PlanningUsage(), limits=planning.PlanningLimits(),
        statement_timeout_ms=300, max_rows=20, trace=trace,
    )
    assert trace.steps[0]["tool"]["elapsed_s"] == 0.0
