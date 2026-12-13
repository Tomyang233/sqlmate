from types import SimpleNamespace

from sqlmate.agent.business_semantics import BUSINESS_SEMANTICS
from sqlmate.agent.repair.protocol import (
    REPAIR_PROMPT,
    build_repair_context,
    is_sandbox_execution_failure,
    repair_sql,
)
from sqlmate.execution.sandbox import SandboxResult
from sqlmate.execution.schema import render_schema


class FakeModel:
    def __init__(self, content):
        self.content = content
        self.messages = []

    def invoke(self, messages):
        self.messages = messages
        return SimpleNamespace(content=self.content, usage_metadata=None, response_metadata={})


def test_is_sandbox_execution_failure_only_triggers_failed_prediction():
    failed = SandboxResult(ok=False, error_code="column_not_found", error_message="missing")
    success = SandboxResult(ok=True)

    assert is_sandbox_execution_failure(failed) is True
    assert is_sandbox_execution_failure(success) is False
    assert is_sandbox_execution_failure(None) is False


def test_repair_sql_keeps_original_context_and_appends_structured_error():
    model = FakeModel("SELECT 1")
    failed_sql = "SELECT bad_column FROM orders"
    error_message = "column \"bad_column\" does not exist"

    repair_sql(
        "我的订单总额是多少？",
        model=model,
        customer_unique_id="customer_1",
        business_semantics=True,
        failed_sql=failed_sql,
        error_code="column_not_found",
        error_message=error_message,
    )

    prompt = model.messages[-1].content
    assert render_schema() in prompt
    assert "### 问题\n我的订单总额是多少？" in prompt
    assert BUSINESS_SEMANTICS in prompt
    assert "customer_unique_id: customer_1" in prompt
    assert REPAIR_PROMPT in prompt
    assert f"### 失败 SQL\n{failed_sql}" in prompt
    assert "error_code: column_not_found" in prompt
    assert f"error_message: {error_message}" in prompt
    assert prompt.index("### Schema") < prompt.index("### 问题") < prompt.index(REPAIR_PROMPT)


def test_repair_context_contains_no_gold_or_attribution_fields():
    context = build_repair_context("SELECT 1", "syntax_error", "syntax error at end")

    assert "gold" not in context.lower()
    assert "expected_error" not in context
    assert "semantic" not in context.lower()
    assert "compare" not in context.lower()


# ---------------------------------------------------------------------------
# M2+M3 组合：澄清终态之后追加有界修复（runner 编排，逻辑在 single_case）
# ---------------------------------------------------------------------------

from sqlmate.agent.generate import Generation
from sqlmate.evaluation import single_case
from sqlmate.evaluation.dataset.dataset import EvalSample
from sqlmate.evaluation.results import EvalItem


def _gold_ok() -> SandboxResult:
    return SandboxResult(ok=True, columns=["n"], rows=[(1,)], row_count=1)


def _failed_pred() -> SandboxResult:
    return SandboxResult(
        ok=False, error_code="column_not_found", error_message="column missing"
    )


def _clarified_item(*, sql: str, attempts: list[dict], final_turn: int = 1) -> EvalItem:
    return EvalItem(
        id="x",
        question="q",
        gold_sql="SELECT 1",
        predicted_sql=sql,
        execution_ok=False,
        ex=False,
        error_code="column_not_found",
        final_turn=final_turn,
        attempts=attempts,
        latency_s=0.4,
        tokens={"input_tokens": 6, "output_tokens": 6, "total_tokens": 12},
        max_turns=2,
        oracle_outcome="matched",
    )


def test_repair_after_clarify_skips_when_adopted_turn_executed(monkeypatch):
    """被采用的澄清轮执行成功（含语义错误）时不触发，保持 M3 只修执行失败。"""
    sample = EvalSample(id="x", question="q", gold_sql="SELECT 1")
    gold_cache = {"SELECT 1": _gold_ok()}
    pred_cache = {"SELECT 1": _gold_ok()}
    item = _clarified_item(sql="SELECT 1", attempts=[{"ex": False}])

    def boom(*args, **kwargs):
        raise AssertionError("不应调用 repair_sql")

    monkeypatch.setattr(single_case, "repair_sql", boom)

    out = single_case.repair_after_clarify(
        item,
        sample,
        gold_cache,
        pred_cache,
        model=None,
        customer_unique_id=None,
        business_semantics=True,
    )

    assert out.repair is not None
    assert out.repair["triggered"] is False
    assert out.repair["stop_reason"] == "not_triggered"
    assert out.repair["tokens"]["repair"] is None
    # 非修复成本整体计入 first，total 与 item 一致，不重复计费
    assert out.repair["tokens"]["first"] == item.tokens
    assert out.repair["tokens"]["total"] == item.tokens
    assert out.final_turn == 1
    assert out.predicted_sql == "SELECT 1"


def test_repair_after_clarify_skips_when_no_sql(monkeypatch):
    """生成异常（无 SQL）没有可执行的失败 SQL，不触发修复。"""
    sample = EvalSample(id="x", question="q", gold_sql="SELECT 1")
    gold_cache = {"SELECT 1": _gold_ok()}
    item = _clarified_item(sql="", attempts=[{"ex": False}])

    monkeypatch.setattr(
        single_case, "repair_sql", lambda *a, **k: pytest.fail("不应调用 repair_sql")
    )

    out = single_case.repair_after_clarify(
        item,
        sample,
        gold_cache,
        {},
        model=None,
        customer_unique_id=None,
        business_semantics=True,
    )

    assert out.repair is not None and out.repair["triggered"] is False
    assert out.predicted_sql == ""


def test_repair_after_clarify_appends_rounds_and_updates_final_turn(monkeypatch):
    """修好时：修复轮追加在澄清 attempts 之后，final_turn 指向实际采用轮。"""
    sample = EvalSample(id="x", question="q", gold_sql="SELECT 1")
    gold_cache = {"SELECT 1": _gold_ok()}
    pred_cache = {"SELECT bad": _failed_pred()}
    attempts = [
        {"sql": "SELECT 1", "ex": False, "tokens": {"total_tokens": 6}, "latency_s": 0.2},
        {"sql": "SELECT bad", "ex": False, "tokens": {"total_tokens": 6}, "latency_s": 0.2},
    ]
    item = _clarified_item(sql="SELECT bad", attempts=attempts, final_turn=2)

    monkeypatch.setattr(
        single_case,
        "repair_sql",
        lambda *a, **k: Generation(
            sql="SELECT 2",
            raw="SELECT 2",
            latency_s=0.5,
            tokens={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        ),
    )
    monkeypatch.setattr(
        single_case,
        "execute_sql",
        lambda sql: _gold_ok() if sql == "SELECT 2" else pred_cache[sql],
    )

    out = single_case.repair_after_clarify(
        item,
        sample,
        gold_cache,
        pred_cache,
        model=None,
        customer_unique_id=None,
        business_semantics=True,
        max_repairs=2,
    )

    assert out.repair is not None
    assert out.repair["triggered"] is True
    assert out.repair["stop_reason"] == "recovered"
    assert out.repair["initial_error_code"] == "column_not_found"
    assert out.repair["recovered"] is True
    assert out.repair["ex_repaired"] is True
    # 澄清 2 轮 + 修复 1 轮；final_turn 指向修复轮（第 3 个 attempt）
    assert len(out.attempts) == 3
    assert out.final_turn == 3
    assert out.predicted_sql == "SELECT 2"
    assert out.execution_ok is True
    assert out.ex is True
    # M2 元数据不被覆盖，M3 只补轨迹
    assert out.max_turns == 2
    assert out.oracle_outcome == "matched"
    # 成本分层：first=澄清轮合计，repair=修复轮，total=两者之和
    assert out.repair["tokens"]["first"]["total_tokens"] == 12
    assert out.repair["tokens"]["repair"]["total_tokens"] == 2
    assert out.repair["tokens"]["total"]["total_tokens"] == 14
    assert out.repair["latency_s"]["repair"] == 0.5
    assert out.tokens == out.repair["tokens"]["total"]


def test_repair_after_clarify_falls_back_to_clarified_turn(monkeypatch):
    """未修好时回退澄清采用的轮：终态字段不动，只补轨迹与成本。"""
    sample = EvalSample(id="x", question="q", gold_sql="SELECT 1")
    gold_cache = {"SELECT 1": _gold_ok()}
    pred_cache = {"SELECT bad": _failed_pred()}
    attempts = [{"sql": "SELECT bad", "ex": False, "tokens": {"total_tokens": 3}, "latency_s": 0.1}]
    item = _clarified_item(sql="SELECT bad", attempts=attempts, final_turn=1)

    monkeypatch.setattr(
        single_case,
        "repair_sql",
        lambda *a, **k: Generation(sql="SELECT bad", raw="SELECT bad", latency_s=0.1),
    )

    out = single_case.repair_after_clarify(
        item,
        sample,
        gold_cache,
        pred_cache,
        model=None,
        customer_unique_id=None,
        business_semantics=True,
        max_repairs=1,
    )

    assert out.repair is not None
    assert out.repair["triggered"] is True
    assert out.repair["stop_reason"] == "repeated_sql"
    assert out.repair["recovered"] is False
    assert out.repair["ex_repaired"] is False
    # 回退：final_turn 与顶层字段仍是澄清采用的轮
    assert out.final_turn == 1
    assert out.predicted_sql == "SELECT bad"
    assert out.execution_ok is False
    assert out.error_code == "column_not_found"
    # 轨迹仍完整：澄清 1 轮 + 重复 SQL 轮
    assert len(out.attempts) == 2


def test_repair_adapter_preserves_failed_attempt_attribution_and_generation_error(monkeypatch):
    sample = EvalSample(id='x', question='q', gold_sql='SELECT 1')
    calls = []

    def generate(*args, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return Generation(sql='SELECT missing', raw='SELECT missing', latency_s=0.2)
        raise RuntimeError('offline')

    monkeypatch.setattr(single_case, 'repair_sql', generate)
    monkeypatch.setattr(single_case, 'execute_sql', lambda sql: SandboxResult(
        ok=False, error_code='column_not_found', error_message='missing column',
    ))
    outcome = single_case._run_repair_loop(
        sample, object(), None, False, _gold_ok(), {},
        failed_sql='bad', error_code='syntax_error', error_message='bad syntax', max_repairs=2,
    )
    assert outcome.stop_reason == 'generation_error'
    assert outcome.selected_pred is None
    assert outcome.repair_count == 2
    assert outcome.attempts[0]['attribution']['label'] == 'column_not_found'
    assert outcome.attempts[0]['attribution']['failure_type'] == 'execution'
    assert outcome.attempts[0]['attribution']['detail'] == 'missing column'
    assert outcome.attempts[1]['attribution']['detail'] == 'offline'
    assert outcome.attempts[1]['latency_s'] == 0.0
    assert calls[1]['failed_sql'] == 'SELECT missing'


def test_combined_cost_adds_clarification_and_repair_latency():
    cost = single_case._combined_cost_block(None, 0.4, [{'latency_s': 0.2, 'tokens': None}])
    assert cost['latency_s'] == {'first': 0.4, 'repair': 0.2, 'total': 0.6}
