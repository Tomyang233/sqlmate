"""独立的有界修复运行内核；只消费失败 SQL 和执行反馈，不接收 gold/EX。"""
import time
from dataclasses import dataclass
from typing import Any, Callable

from sqlmate.observability.model_http import model_http_phase
from sqlmate.execution.sandbox import SandboxResult, execute_sql
from sqlmate.agent.generate import Generation
from sqlmate.agent.repair.protocol import MAX_REPAIRS, repair_sql
from sqlmate.agent.state import AgentPhase, AgentState


@dataclass(frozen=True)
class RepairAttempt:
    number: int
    generation: Generation | None
    execution: SandboxResult | None
    error_code: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class RepairResult:
    attempts: tuple[RepairAttempt, ...]
    selected: RepairAttempt | None
    stop_reason: str
    state_history: tuple[AgentPhase, ...]


@model_http_phase("repair")
def run_repair(
    question: str,
    model: Any | None = None,
    customer_unique_id: str | None = None,
    *,
    business_semantics: bool = False,
    failed_sql: str,
    error_code: str | None,
    error_message: str | None,
    max_repairs: int = MAX_REPAIRS,
    start_attempt_no: int = 2,
    generate: Callable[..., Generation] | None = None,
    execute: Callable[[str], SandboxResult] | None = None,
    state: AgentState | None = None,
    deadline: float | None = None,
) -> RepairResult:
    """首个可执行修复即停止；重复上一 SQL、生成异常或预算耗尽也停止。

    execute 的生产实现必须经过 execute_sql；注入接口供缓存包装与离线单测使用。
    """
    standalone = state is None
    state = state if state is not None else AgentState()
    state.transition(AgentPhase.FIXING)
    generate = generate or repair_sql
    execute = execute or execute_sql
    attempts: list[RepairAttempt] = []
    selected = None
    reason = "max_repairs"
    for index in range(max(0, max_repairs)):
        if deadline is not None and time.monotonic() >= deadline:
            reason = "time_budget"
            break
        if index:
            state.transition(AgentPhase.FIXING)
        number = start_attempt_no + index
        try:
            generation = generate(
                question, model, customer_unique_id,
                business_semantics=business_semantics,
                failed_sql=failed_sql, error_code=error_code, error_message=error_message,
            )
        except Exception as exc:
            attempts.append(RepairAttempt(number, None, None, f"llm_error: {type(exc).__name__}", str(exc)))
            reason = "generation_error"
            break
        if generation.sql == failed_sql:
            attempts.append(RepairAttempt(number, generation, None, "repeated_sql", "repeated SQL"))
            reason = "repeated_sql"
            break
        state.transition(AgentPhase.EXECUTING)
        pred = execute(generation.sql)
        attempt = RepairAttempt(number, generation, pred, pred.error_code, pred.error_message)
        attempts.append(attempt)
        if pred.ok:
            selected = attempt
            reason = "recovered"
            break
        failed_sql, error_code, error_message = generation.sql, pred.error_code, pred.error_message
    return RepairResult(tuple(attempts), selected, reason, state.finish() if standalone else state.history)
