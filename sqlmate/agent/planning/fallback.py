"""有截止时间的基线生成和 M3 回退。"""
from __future__ import annotations

import time
from dataclasses import replace
from functools import partial
from typing import Any, Callable

from sqlmate.agent.generate import Generation
from sqlmate.agent.knowledge_context import TurnKnowledge
from sqlmate.agent.planning.output_labels import OUTPUT_LABEL_MISMATCH, output_label_feedback, required_output_labels
from sqlmate.agent.planning.trace import trace_sql
from sqlmate.agent.repair.loop import run_repair
from sqlmate.agent.repair.protocol import is_sandbox_execution_failure, repair_sql
from sqlmate.agent.state import AgentState
from sqlmate.agent.turn import RuntimeTurn, run_turn
from sqlmate.execution.sandbox import SandboxResult
from sqlmate.observability.model_http import model_http_phase
from sqlmate.llm import ModelDeadlineExceeded, call_model_before, create_chat_model
from sqlmate.settings import get_settings

FALLBACK_TIMEOUT = "planning_fallback_time_budget"
_TOKEN_FIELDS = ("input_tokens", "output_tokens", "total_tokens")


class _DeadlineModel:
    """对同步模型等待设置总时限，沿用 SDK 重试设置。"""

    def __init__(self, model: Any, deadline: float) -> None:
        self.model = model
        self.deadline = deadline

    def invoke(self, messages: Any) -> Any:
        def request() -> Any:
            model = self.model
            if model is None:
                settings = get_settings()
                remaining = self.deadline - time.monotonic()
                if remaining <= 0:
                    raise ModelDeadlineExceeded
                model = create_chat_model(
                    streaming=False, enable_thinking=settings.llm_enable_thinking,
                    settings=settings.model_copy(update={"llm_timeout": min(settings.llm_timeout, remaining)}),
                )
            if time.monotonic() >= self.deadline:
                raise ModelDeadlineExceeded
            return model.invoke(messages)

        return call_model_before(self.deadline, request)


def _error_code(code: str | None) -> str | None:
    return FALLBACK_TIMEOUT if code in (
        "llm_error: ModelDeadlineExceeded", "llm_error: GatewayPacingDeadline",
    ) else code


def _attempt(
    kind: str, generation: Generation | None, execution: SandboxResult | None, code: str | None,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "sql": trace_sql(generation.sql) if generation else "",
        "execution_ok": execution is not None and execution.ok,
        "error_code": _error_code(code),
        "tokens": generation.tokens if generation else None,
    }


@model_http_phase("fallback")
def run_planning_fallback(
    question: str,
    model: Any,
    *,
    generate: Callable[[Any], Generation],
    execute: Callable[[str], SandboxResult],
    state: AgentState,
    deadline: float,
    max_repairs: int,
    customer_unique_id: str | None,
    business_semantics: bool,
    clarification: str | None,
    knowledge: TurnKnowledge | None,
) -> tuple[RuntimeTurn | None, dict[str, Any]]:
    started = time.monotonic()
    trace: dict[str, Any] = {
        "available_s": round(max(0, deadline - started), 6),
        "elapsed_s": 0.0,
        "stop_reason": "time_budget",
        "attempts": [],
        "selected_attempt": None,
        "tokens": None,
        "token_usage_missing": False,
        "repair_count": 0,
    }
    if started >= deadline:
        return None, trace
    expected_labels = required_output_labels(question)

    def bounded_execute(sql: str) -> SandboxResult:
        if time.monotonic() < deadline:
            result = execute(sql)
            if result.ok:
                feedback = output_label_feedback(sql, expected_labels)
                if feedback is not None:
                    result = SandboxResult(
                        ok=False, error_code=OUTPUT_LABEL_MISMATCH, error_message=feedback,
                        elapsed_ms=result.elapsed_ms,
                    )
            if time.monotonic() < deadline:
                return result
        return SandboxResult(ok=False, error_code=FALLBACK_TIMEOUT)

    bounded_model = _DeadlineModel(model, deadline)
    baseline = run_turn(lambda: generate(bounded_model), execute=bounded_execute, state=state)
    baseline = replace(baseline, error_code=_error_code(baseline.error_code))
    generation, execution = baseline.generation, baseline.execution
    selected = baseline
    attempts = [_attempt("generate", generation, execution, baseline.error_code)]
    selected_attempt = 1 if generation and generation.sql else None
    if execution is not None and execution.ok:
        stop_reason = "baseline_executed"
    elif baseline.error_code == FALLBACK_TIMEOUT or time.monotonic() >= deadline:
        stop_reason = "time_budget"
    else:
        stop_reason = "baseline_failed"

    if (
        max_repairs > 0 and generation is not None and generation.sql
        and is_sandbox_execution_failure(execution) and time.monotonic() < deadline
    ):
        reused = replace(knowledge, reused=True) if knowledge is not None else None
        repaired = run_repair(
            question, bounded_model, customer_unique_id,
            business_semantics=business_semantics, failed_sql=generation.sql,
            error_code=baseline.error_code, error_message=baseline.error_message,
            max_repairs=max_repairs, generate=partial(repair_sql, clarification=clarification, knowledge=reused),
            execute=bounded_execute, state=state, deadline=deadline,
        )
        attempts.extend(
            _attempt("repair", item.generation, item.execution, item.error_code)
            for item in repaired.attempts
        )
        stop_reason = "time_budget" if attempts[-1]["error_code"] == FALLBACK_TIMEOUT else repaired.stop_reason
        if repaired.selected is not None:
            chosen = repaired.selected
            selected = replace(baseline, generation=chosen.generation, execution=chosen.execution,
                               error_code=chosen.error_code, error_message=chosen.error_message)
            selected_attempt = chosen.number

    spent = [attempt["tokens"] for attempt in attempts if attempt["tokens"]]
    trace.update(
        elapsed_s=round(time.monotonic() - started, 6), stop_reason=stop_reason, attempts=attempts,
        selected_attempt=selected_attempt, repair_count=len(attempts) - 1,
        tokens={name: sum(tokens.get(name, 0) for tokens in spent) for name in _TOKEN_FIELDS} if spent else None,
        token_usage_missing=len(spent) != len(attempts),
    )
    return selected, trace
