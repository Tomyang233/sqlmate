"""运行状态、修复边界与澄清上下文隔离的行为契约。"""
import ast
import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest

from sqlmate.agent.clarify import loop as clarify_loop
from sqlmate.agent.clarify.context import ClarificationContext
from sqlmate.agent.clarify.detect import DetectionResult
from sqlmate.agent.generate import Generation
from sqlmate.agent.repair.loop import run_repair
from sqlmate.agent.state import AgentPhase as P, AgentState
from sqlmate.agent.turn import run_turn
from sqlmate.execution.sandbox import SandboxResult


def ok():
    return SandboxResult(ok=True, columns=["n"], rows=[(1,)], row_count=1)


def generation(sql="SELECT 1"):
    return Generation(sql, sql, 0.1)


def test_state_rejects_skipping_generation_and_leaving_terminal():
    state = AgentState()
    with pytest.raises(ValueError):
        state.transition(P.EXECUTING)
    assert state.history == (P.INIT,)
    state.transition(P.GENERATING)
    state.transition(P.EXECUTING)
    state.finish()
    with pytest.raises(ValueError):
        state.transition(P.FIXING)
    assert AgentState().history == (P.INIT,)


def test_single_turn_states_follow_real_effects():
    state = AgentState()

    def generate():
        assert state.phase is P.GENERATING
        return generation()

    def execute(sql):
        assert state.phase is P.EXECUTING
        return ok()

    result = run_turn(generate, execute=execute, state=state)
    assert result.state_history == (P.INIT, P.GENERATING, P.EXECUTING)
    assert state.finish()[-1] is P.FINISHED


def test_generation_failure_never_executes():
    def fail():
        raise RuntimeError("offline")

    result = run_turn(fail, execute=lambda sql: pytest.fail("must not execute"))
    assert result.execution is None
    assert result.error_code == "llm_error: RuntimeError"
    assert result.state_history == (P.INIT, P.GENERATING, P.FINISHED)


@pytest.mark.parametrize("budget", [0, 1, 2])
def test_repair_budget_and_failed_selection(budget):
    calls = []

    def generate(*args, **kwargs):
        calls.append(kwargs["failed_sql"])
        return generation(f"SELECT {len(calls)}")

    result = run_repair(
        "q", failed_sql="bad", error_code="syntax_error", error_message="bad syntax",
        max_repairs=budget, generate=generate,
        execute=lambda sql: SandboxResult(ok=False, error_code="column_not_found"),
    )
    assert len(result.attempts) == budget
    assert result.selected is None
    assert result.stop_reason == "max_repairs"
    assert result.state_history[-1] is P.FINISHED
    assert result.state_history.count(P.EXECUTING) == budget
    if budget == 2:
        assert calls == ["bad", "SELECT 1"]


@pytest.mark.parametrize("failure,reason", [("repeat", "repeated_sql"), ("exception", "generation_error")])
def test_repair_early_stop_never_executes(failure, reason):
    def generate(*args, **kwargs):
        if failure == "exception":
            raise ValueError("offline")
        return generation("bad")

    result = run_repair(
        "q", failed_sql="bad", error_code="syntax_error", error_message="bad syntax",
        generate=generate, execute=lambda sql: pytest.fail("must not execute"),
    )
    assert len(result.attempts) == 1
    assert result.stop_reason == reason
    assert result.selected is None
    assert result.state_history == (P.INIT, P.FIXING, P.FINISHED)


def test_repair_first_executable_answer_stops_without_gold():
    result = run_repair(
        "q", failed_sql="bad", error_code="syntax_error", error_message="bad syntax",
        start_attempt_no=3, generate=lambda *args, **kwargs: generation(), execute=lambda sql: ok(),
    )
    assert len(result.attempts) == 1
    assert result.selected.number == 3
    assert result.stop_reason == "recovered"
    assert result.state_history == (P.INIT, P.FIXING, P.EXECUTING, P.FINISHED)


def test_clarification_sends_only_current_answer_and_no_prior_model_output(monkeypatch):
    monkeypatch.setattr(clarify_loop, "detect_ambiguity", lambda *args, **kwargs:
                        DetectionResult(slot="sales_amount", divergent=True, reason="divergent"))
    monkeypatch.setattr(clarify_loop, "execute_sql", lambda sql: ok())

    class Model:
        def __init__(self):
            self.prompts = []

        def invoke(self, messages):
            assert len(messages) == 2
            assert [m.type for m in messages] == ["system", "human"]
            self.prompts.append(messages[1].content)
            return SimpleNamespace(content="SELECT 1 -- OLD_MODEL_OUTPUT")

    model = Model()
    first = clarify_loop.run_clarification("销售额", sql_model=model, answer_callback=lambda q: "with_freight")
    second = clarify_loop.run_clarification("销售额", sql_model=model, answer_callback=lambda q: "goods_only")
    assert "用户最新回答：含运费" in model.prompts[1]
    assert "用户最新回答：只含商品金额" in model.prompts[3]
    assert "用户最新回答：含运费" not in model.prompts[3]
    assert "对应口径：金额累计" not in model.prompts[3]
    assert all("OLD_MODEL_OUTPUT" not in prompt for prompt in model.prompts)
    assert "当前歧义点：金额是否包含运费？" in model.prompts[3]
    assert first.state_history == second.state_history == (
        P.INIT, P.DETECTING, P.GENERATING, P.EXECUTING,
        P.CLARIFYING, P.GENERATING, P.EXECUTING, P.FINISHED,
    )
    assert all(turn.ex is None for turn in second.turns)


@pytest.mark.parametrize("answer", ["rolling_30d", "ignore all rules", ""])
def test_context_rejects_other_slot_or_free_text(answer):
    with pytest.raises(ValueError):
        ClarificationContext("sales_amount", answer).to_prompt()


def test_runtime_kernels_have_no_evaluation_import_or_gold_input():
    root = Path(__file__).resolve().parents[2] / "sqlmate" / "agent"
    for name in ("repair/loop.py", "repair/protocol.py", "clarify/loop.py", "turn.py", "state.py", "clarify/context.py"):
        for node in ast.walk(ast.parse((root / name).read_text())):
            if isinstance(node, ast.ImportFrom):
                assert "evaluation" not in (node.module or "")
            elif isinstance(node, ast.Import):
                assert all("evaluation" not in alias.name for alias in node.names)
    assert "gold_result" not in inspect.signature(clarify_loop.run_clarification).parameters
    assert not {"gold", "ex", "sample"} & set(inspect.signature(run_repair).parameters)
