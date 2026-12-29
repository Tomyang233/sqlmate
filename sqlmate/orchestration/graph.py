"""在线会话图（阶段 7.3）：1:1 包装澄清内核，中断 / 恢复承接跨请求作答。

``session_id`` 映射 LangGraph ``thread_id``；首跑在 ``clarify`` 节点的
``interrupt`` 处挂起，作答请求以 ``Command(resume=option_id)`` 恢复。
恢复只续跑第二轮，检测与首轮生成结论取自 checkpointer，不会重复模型调用。
评测链路不使用本模块；graph 结果不作 EX 依据。
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from sqlmate.agent.clarify.loop import MAX_TURNS, continue_after_choice, run_first_turn
from sqlmate.agent.state import AgentPhase, AgentState
from sqlmate.agent.planning.loop import PlanningLimits
from sqlmate.agent.knowledge_context import KnowledgeLookup

from .state import GraphState, decode_first, encode_first, encode_result

PhaseHook = Callable[[AgentPhase], None]

# 进度回调只影响在线 SSE，不写进图状态（不可序列化，也不参与恢复决策）。
_phase_hook: ContextVar[PhaseHook | None] = ContextVar("sqlmate_phase_hook", default=None)


@contextmanager
def phase_listener(hook: PhaseHook) -> Generator[None, None, None]:
    """在当前线程内把状态转移转给 SSE；钩子异常不影响运行内核。"""
    token = _phase_hook.set(hook)
    try:
        yield
    finally:
        _phase_hook.reset(token)


def _emit_phase(phase: AgentPhase) -> None:
    hook = _phase_hook.get()
    if hook is None:
        return
    try:
        hook(phase)
    except Exception:
        return


def build_graph(
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    *,
    knowledge_lookup: KnowledgeLookup | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """编译在线会话图；``checkpointer`` 为 None 时不具备跨请求恢复能力。"""

    def first_turn_node(state: GraphState) -> dict[str, Any]:
        question = state.get("question")
        assert question is not None, "图状态缺少 question"
        agent_state = AgentState(on_transition=_emit_phase)
        limits = state.get("planning_limits")
        optional_kwargs: dict[str, Any] = {}
        if limits is not None:
            optional_kwargs["planning_limits"] = PlanningLimits.model_validate(limits)
        if knowledge_lookup is not None:
            optional_kwargs["knowledge_lookup"] = knowledge_lookup
        first = run_first_turn(
            question,
            business_semantics=state.get("business_semantics", True),
            customer_unique_id=state.get("customer_unique_id"),
            max_turns=state.get("max_turns", MAX_TURNS),
            statement_timeout_ms=state.get("statement_timeout_ms"),
            max_rows=state.get("max_rows"),
            **optional_kwargs,
            state=agent_state,
        )
        return {
            "first": encode_first(first, phases=agent_state.history),
            "result": encode_result(first.result) if first.result is not None else None,
        }

    def clarify_node(state: GraphState) -> dict[str, Any]:
        first_payload = state.get("first")
        assert first_payload is not None, "路由保证首轮已写入图状态"
        question_payload = first_payload["question"]
        # 首跑在此挂起；恢复时 interrupt 返回 Command(resume=...) 的 option_id。
        answer = interrupt(question_payload)

        first = decode_first(first_payload)
        question = state.get("question")
        assert question is not None, "图状态缺少 question"
        limits = state.get("planning_limits")
        choice_kwargs: dict[str, Any] = {}
        if limits is not None:
            choice_kwargs["planning_limits"] = PlanningLimits.model_validate(limits)
        if knowledge_lookup is not None:
            choice_kwargs["knowledge_lookup"] = knowledge_lookup
        result = continue_after_choice(
            question,
            first,
            answer if isinstance(answer, str) else None,
            business_semantics=state.get("business_semantics", True),
            customer_unique_id=state.get("customer_unique_id"),
            max_turns=state.get("max_turns", MAX_TURNS),
            statement_timeout_ms=state.get("statement_timeout_ms"),
            max_rows=state.get("max_rows"),
            **choice_kwargs,
            on_phase=_emit_phase,
        )
        # 两段轨迹拼回完整状态历史：首轮段 + 续跑段（去掉重复 INIT）+ FINISHED
        first_phases = tuple(AgentPhase(phase) for phase in first_payload["phases"])
        history = first_phases + result.state_history[1:] + (AgentPhase.FINISHED,)
        return {"result": encode_result(replace(result, state_history=history))}

    def route_after_first(state: GraphState) -> str:
        return "clarify" if state.get("result") is None else END

    builder = StateGraph(GraphState)
    builder.add_node("first_turn", first_turn_node)
    builder.add_node("clarify", clarify_node)
    builder.add_edge(START, "first_turn")
    builder.add_conditional_edges("first_turn", route_after_first, ["clarify", END])
    builder.add_edge("clarify", END)
    return builder.compile(checkpointer=checkpointer)
