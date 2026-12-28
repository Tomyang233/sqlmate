"""单轮运行：生成、沙箱执行与运行事实，不计算评测指标。"""
import time
from dataclasses import dataclass
from typing import Callable

from ..execution.sandbox import SandboxResult, execute_sql
from .generate import Generation
from .state import AgentPhase, AgentState


@dataclass(frozen=True)
class RuntimeTurn:
    generation: Generation | None
    execution: SandboxResult | None
    error_code: str | None
    error_message: str | None
    latency_s: float
    state_history: tuple[AgentPhase, ...]


def run_turn(
    generate: Callable[[], Generation],
    *,
    execute: Callable[[str], SandboxResult] = execute_sql,
    state: AgentState | None = None,
) -> RuntimeTurn:
    """共享 state 时由外层编排收尾；独立运行时自行进入 FINISHED。"""
    standalone = state is None
    state = state if state is not None else AgentState()
    if state.phase != AgentPhase.GENERATING:
        state.transition(AgentPhase.GENERATING)
    started = time.perf_counter()
    try:
        generation = generate()
    except Exception as exc:
        history = state.finish() if standalone else state.history
        return RuntimeTurn(None, None, f"llm_error: {type(exc).__name__}", str(exc),
                           time.perf_counter() - started, history)
    state.transition(AgentPhase.EXECUTING)
    execution = execute(generation.sql)
    history = state.finish() if standalone else state.history
    return RuntimeTurn(generation, execution, execution.error_code, execution.error_message,
                       generation.latency_s, history)
