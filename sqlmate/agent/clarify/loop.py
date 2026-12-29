"""M2 澄清编排循环（阶段 4.2）：检测 → 追问 → 重生成。

本模块只交付**编排内核 + 轨迹数据契约**：

- 用户作答通过抽象回调 ``answer_callback`` 注入，不实现 oracle（oracle 归 4.3）；
- 不接 runner 批量、不落盘 ``turns[]``（归 4.3）；
- 生成链路不读取评测样本的歧义标注与候选 SQL 字段，与 4.0 的无泄漏边界一致
  （由 ``tests/unit/test_clarify.py`` 静态扫描保护）。

轮次模型：``max_turns=2`` 表示一次基线生成（无澄清，对应 ``EX@first``）+ 最多
一次澄清后重生成（对应 ``EX@final``）。检测阶段内部生成的候选 SQL 只用于分歧
判定，不计入轨迹轮次。任一环节异常都保守降级为不追问、回退基线结果，避免
澄清把原本正确的答案搞砸（G4：dev EX 不低于 A1.1）。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from typing import Any, Callable

from sqlmate.execution.sandbox import DEFAULT_MAX_ROWS, DEFAULT_TIMEOUT_MS, ExecKwargs, SandboxResult, execute_sql
from sqlmate.agent.clarify.protocol import (
    ClarificationOption,
    ClarificationQuestion,
    ClarificationSlot,
    build_question,
)
from sqlmate.agent.clarify.context import ClarificationContext
from sqlmate.agent.clarify.knowledge import ground_options
from sqlmate.agent.knowledge_context import KnowledgeLookup
from sqlmate.agent.state import AgentPhase, AgentState
from sqlmate.agent.clarify.detect import DetectionResult, detect_ambiguity
from sqlmate.agent.generate import Generation, generate_sql
from sqlmate.agent.turn import run_turn
from sqlmate.agent.planning.loop import FALLBACK_RESERVE_FRACTION, PlanningLimits, PlanningUsage, plan_query
from sqlmate.agent.planning.fallback import run_planning_fallback
from sqlmate.agent.planning.trace import PlanningTrace

CLARIFY_LOOP_VERSION = "v2"
MAX_TURNS = 2  # 一轮基线生成 + 最多一轮澄清后重生成

# 终止原因
TERM_NO_CLARIFY = "no_clarify"  # 检测不追问，基线生成即终态
TERM_CLARIFIED = "clarified"  # 追问并完成重生成
TERM_MAX_TURNS = "max_turns"  # 达到轮次上限，未做澄清
TERM_DEGRADED = "degraded"  # 异常降级，回退基线

AnswerCallback = Callable[[ClarificationQuestion], str | None]


@dataclass(frozen=True)
class ClarifyTurn:
    """单轮生成轨迹；``asked_slot`` 为 None 表示该轮未追问（基线轮）。"""

    turn: int
    asked_slot: ClarificationSlot | None
    options: tuple[ClarificationOption, ...]
    answer: str | None  # 用户选的 option_id；未追问为 None
    sql: str
    execution_ok: bool
    ex: bool | None  # 运行时恒为 None；仅供评测适配层事后标注
    error_code: str | None
    latency_s: float
    tokens: dict[str, int] | None
    execution: SandboxResult | None = None
    knowledge: dict[str, Any] | None = None
    planning_slot: ClarificationSlot | None = None
    planning: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "turn": self.turn,
            "asked_slot": self.asked_slot,
            "options": [option.to_dict() for option in self.options],
            **({"knowledge": self.knowledge} if self.knowledge is not None else {}),
            **({"planning": self.planning} if self.planning is not None else {}),
            "answer": self.answer,
            "sql": self.sql,
            "execution_ok": self.execution_ok,
            "ex": self.ex,
            "error_code": self.error_code,
            "latency_s": round(self.latency_s, 3),
            "tokens": self.tokens,
        }


@dataclass(frozen=True)
class ClarifyResult:
    """澄清编排的完整结果；``final_turn`` 指向最终采用的轮次（1-based）。"""

    question: str
    turns: tuple[ClarifyTurn, ...]
    final_turn: int
    detection: DetectionResult | None
    business_semantics: bool
    max_turns: int
    terminated_reason: str
    state_history: tuple[AgentPhase, ...] = ()

    @property
    def final_sql(self) -> str:
        return self._turn(self.final_turn).sql

    @property
    def final_ex(self) -> bool | None:
        return self._turn(self.final_turn).ex

    @property
    def first_ex(self) -> bool | None:
        return self.turns[0].ex if self.turns else None

    def _turn(self, turn_no: int) -> ClarifyTurn:
        for turn in self.turns:
            if turn.turn == turn_no:
                return turn
        raise IndexError(f"turn {turn_no} not found in result")

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": CLARIFY_LOOP_VERSION,
            "question": self.question,
            "turns": [turn.to_dict() for turn in self.turns],
            "final_turn": self.final_turn,
            "final_sql": self.final_sql,
            "final_ex": self.final_ex,
            "first_ex": self.first_ex,
            "detection": self.detection.to_dict() if self.detection is not None else None,
            "business_semantics": self.business_semantics,
            "max_turns": self.max_turns,
            "terminated_reason": self.terminated_reason,
            "state_history": [phase.value for phase in self.state_history],
        }


@dataclass(frozen=True)
class FirstTurn:
    """首轮（检测 + 基线生成）结果，供图编排在中断前持久化。

    ``question`` 非 None 表示命中歧义、等待作答；``result`` 非 None 表示首轮即终态。
    续跑时把本对象交给 :func:`continue_after_choice`，不再重跑检测与 turn 1，
    避免恢复路径重复模型调用或改写已有结论。
    """

    detection: DetectionResult | None
    turn: ClarifyTurn
    question: ClarificationQuestion | None
    result: ClarifyResult | None
    planning_usage: PlanningUsage | None = None


def run_clarification(
    question: str,
    *,
    answer_callback: AnswerCallback,
    sql_model: Any | None = None,
    fast_model: Any | None = None,
    business_semantics: bool = True,
    customer_unique_id: str | None = None,
    max_turns: int = MAX_TURNS,
    detection: DetectionResult | None = None,
    on_phase: Callable[[AgentPhase], None] | None = None,
    statement_timeout_ms: int | None = None,
    max_rows: int | None = None,
    knowledge_lookup: KnowledgeLookup | None = None,
    planning_limits: PlanningLimits | None = None,
) -> ClarifyResult:
    """跑一轮澄清编排：先检测，命中则追问并重生成，否则走基线。

    ``answer_callback`` 接收协议问题，返回选项 id；返回 None / 抛异常 / 返回
    非法 id 都视为弃权，保守降级为不追问。运行内核不接收 gold，EX 由评测适配层填充。

    ``detection`` 非 None 时跳过检测并复用调用方已有的检测结论：服务层（阶段 6）
    在用户作答后的第二个请求里续跑同一轮澄清，避免重跑检测导致槽位漂移；
    默认 None 时行为与评测链路完全一致。
    ``on_phase`` 在每次状态转移后回调，供服务层推送 SSE 进度，不参与选答路由。
    ``statement_timeout_ms`` / ``max_rows`` 仅在线服务层覆盖沙箱默认；评测链路
    不传，保持既有执行口径不变。

    实现拆成 :func:`run_first_turn` 与 :func:`continue_after_choice`：单请求回调式
    调用与图编排的中断 / 恢复共用同一内核，行为与轨迹不变。
    """
    state = AgentState(on_transition=on_phase)
    first = run_first_turn(
        question,
        sql_model=sql_model,
        fast_model=fast_model,
        business_semantics=business_semantics,
        customer_unique_id=customer_unique_id,
        max_turns=max_turns,
        detection=detection,
        on_phase=on_phase,
        statement_timeout_ms=statement_timeout_ms,
        max_rows=max_rows,
        knowledge_lookup=knowledge_lookup,
        planning_limits=planning_limits,
        state=state,
    )
    if first.result is not None:
        return first.result
    question_obj = first.question
    assert question_obj is not None  # 非终态首轮必有待作答问题

    # 用户作答：异常 / None / 非法 id 一律视为弃权
    answer: str | None = None
    try:
        answer = answer_callback(question_obj)
    except Exception:
        answer = None

    return continue_after_choice(
        question,
        first,
        answer,
        sql_model=sql_model,
        business_semantics=business_semantics,
        customer_unique_id=customer_unique_id,
        max_turns=max_turns,
        statement_timeout_ms=statement_timeout_ms,
        max_rows=max_rows,
        knowledge_lookup=knowledge_lookup,
        planning_limits=planning_limits,
        state=state,
    )


def run_first_turn(
    question: str,
    *,
    sql_model: Any | None = None,
    fast_model: Any | None = None,
    business_semantics: bool = True,
    customer_unique_id: str | None = None,
    max_turns: int = MAX_TURNS,
    detection: DetectionResult | None = None,
    on_phase: Callable[[AgentPhase], None] | None = None,
    statement_timeout_ms: int | None = None,
    max_rows: int | None = None,
    knowledge_lookup: KnowledgeLookup | None = None,
    planning_limits: PlanningLimits | None = None,
    state: AgentState | None = None,
) -> FirstTurn:
    """检测 + 基线生成（turn 1）；命中歧义时停在待作答状态并转入 CLARIFYING。"""
    if max_turns < 1:
        raise ValueError("max_turns 必须 >= 1")
    state = state if state is not None else AgentState(on_transition=on_phase)

    # 1. 检测歧义；任何异常降级为不追问（detection=None）
    if detection is None:
        state.transition(AgentPhase.DETECTING)
        try:
            detection = detect_ambiguity(
                question,
                classifier=fast_model,
                sql_model=sql_model,
                business_semantics=business_semantics,
                customer_unique_id=customer_unique_id,
                statement_timeout_ms=statement_timeout_ms,
                max_rows=max_rows,
            )
        except Exception:
            detection = None

    planning_usage = PlanningUsage() if planning_limits is not None else None
    detected = detection is not None and detection.should_clarify

    # 2. 基线生成（turn 1，无澄清）—— 始终执行，对应 EX@first
    base_turn = _generate_turn(
        turn_no=1,
        question=question,
        model=sql_model,
        asked_slot=None,
        options=(),
        answer=None,
        clarification=None,
        business_semantics=business_semantics,
        customer_unique_id=customer_unique_id,
        state=state,
        statement_timeout_ms=statement_timeout_ms,
        max_rows=max_rows,
        knowledge_lookup=knowledge_lookup,
        planning_limits=planning_limits,
        planning_usage=planning_usage,
        allow_planning_clarification=max_turns > 1,
        clarification_pending=bool(detected and detection and detection.slot and max_turns > 1),
    )

    # 3. 不追问 / 达到轮次上限 / 缺槽位 → 首轮即终态
    if not detected and base_turn.planning_slot is None:
        reason = TERM_DEGRADED if planning_usage is not None and not base_turn.execution_ok else TERM_NO_CLARIFY
        return FirstTurn(
            detection=detection,
            turn=base_turn,
            question=None,
            result=_finished(question, (base_turn,), 1, detection, business_semantics,
                             max_turns, reason, state),
        )

    # 达到轮次上限（如 max_turns=1 的消融）→ 不澄清
    if max_turns <= 1:
        return FirstTurn(
            detection=detection,
            turn=base_turn,
            question=None,
            result=_finished(question, (base_turn,), 1, detection, business_semantics,
                             max_turns, TERM_MAX_TURNS, state),
        )

    state.transition(AgentPhase.CLARIFYING)
    slot = (detection.slot if detected and detection is not None else None) or base_turn.planning_slot
    if slot is None:
        return FirstTurn(
            detection=detection,
            turn=base_turn,
            question=None,
            result=_finished(question, (base_turn,), 1, detection, business_semantics,
                             max_turns, TERM_DEGRADED, state),
        )
    clarification = ground_options(build_question(slot), base_turn.knowledge)
    option_citations = {option.id: list(option.sources) for option in clarification.options if option.sources}
    if option_citations and base_turn.knowledge is not None:
        base_turn = replace(base_turn, knowledge={**base_turn.knowledge, "option_citations": option_citations})
    return FirstTurn(
        detection=detection,
        turn=base_turn,
        question=clarification,
        result=None,
        planning_usage=planning_usage,
    )


def continue_after_choice(
    question: str,
    first: FirstTurn,
    option_id: str | None,
    *,
    sql_model: Any | None = None,
    business_semantics: bool = True,
    customer_unique_id: str | None = None,
    max_turns: int = MAX_TURNS,
    on_phase: Callable[[AgentPhase], None] | None = None,
    statement_timeout_ms: int | None = None,
    max_rows: int | None = None,
    knowledge_lookup: KnowledgeLookup | None = None,
    planning_limits: PlanningLimits | None = None,
    state: AgentState | None = None,
) -> ClarifyResult:
    """用首轮结论续跑：不重跑检测与 turn 1，非法作答保守回退基线。

    独立调用（``state=None``，如图节点）只记录本段轨迹、不补全首轮状态历史；
    传入首轮的状态机则续写同一轨迹，与单请求路径一致。
    """
    if first.result is not None:
        return first.result
    question_obj = first.question
    assert question_obj is not None  # 非终态首轮必有待作答问题
    shared_state = state is not None
    state = state if state is not None else AgentState(on_transition=on_phase)

    selected = (
        next((o for o in question_obj.options if o.id == option_id), None)
        if option_id is not None
        else None
    )
    recover_abstention = (
        selected is None and not first.turn.execution_ok and max_turns > 1
        and planning_limits is not None and first.planning_usage is not None
    )
    if selected is None and not recover_abstention:
        return _finished(question, (first.turn,), 1, first.detection, business_semantics,
                         max_turns, TERM_DEGRADED, state, finish=shared_state)

    # 4. 澄清后重生成（turn 2）
    clarification = ClarificationContext(question_obj.slot, selected.id).to_prompt() if selected is not None else None
    clar_turn = _generate_turn(
        turn_no=2,
        question=question,
        model=sql_model,
        asked_slot=question_obj.slot,
        options=question_obj.options,
        answer=selected.id if selected is not None else None,
        clarification=clarification,
        business_semantics=business_semantics,
        customer_unique_id=customer_unique_id,
        state=state,
        statement_timeout_ms=statement_timeout_ms,
        max_rows=max_rows,
        knowledge_lookup=knowledge_lookup,
        planning_limits=planning_limits,
        planning_usage=replace(first.planning_usage) if first.planning_usage is not None else None,
    )

    if clar_turn.execution_ok:
        return _finished(question, (first.turn, clar_turn), 2, first.detection,
                         business_semantics, max_turns, TERM_DEGRADED if recover_abstention else TERM_CLARIFIED,
                         state, finish=shared_state)
    # 澄清生成执行失败 → 保守回退基线，不让澄清把正确答案搞砸
    return _finished(question, (first.turn, clar_turn), 1, first.detection,
                     business_semantics, max_turns, TERM_DEGRADED, state, finish=shared_state)


def _finished(
    question: str,
    turns: tuple[ClarifyTurn, ...],
    final_turn: int,
    detection: DetectionResult | None,
    business_semantics: bool,
    max_turns: int,
    terminated_reason: str,
    state: AgentState,
    *,
    finish: bool = True,
) -> ClarifyResult:
    """收尾成结果对象；``finish`` 为 False 时保留未结束的本段轨迹。"""
    state_history = state.finish() if finish else state.history
    return ClarifyResult(
        question=question,
        turns=turns,
        final_turn=final_turn,
        detection=detection,
        business_semantics=business_semantics,
        max_turns=max_turns,
        terminated_reason=terminated_reason,
        state_history=state_history,
    )


def _generate_turn(
    turn_no: int,
    question: str,
    model: Any | None,
    *,
    asked_slot: ClarificationSlot | None,
    options: tuple[ClarificationOption, ...],
    answer: str | None,
    clarification: str | None,
    business_semantics: bool,
    customer_unique_id: str | None,
    state: AgentState,
    statement_timeout_ms: int | None = None,
    max_rows: int | None = None,
    knowledge_lookup: KnowledgeLookup | None = None,
    planning_limits: PlanningLimits | None = None,
    planning_usage: PlanningUsage | None = None,
    allow_planning_clarification: bool = False,
    clarification_pending: bool = False,
) -> ClarifyTurn:
    """生成并执行一轮；EX 由评测适配层计算，生成异常记为 llm_error。"""
    exec_kwargs: ExecKwargs = {}
    if statement_timeout_ms is not None:
        exec_kwargs["statement_timeout_ms"] = statement_timeout_ms
    if max_rows is not None:
        exec_kwargs["max_rows"] = max_rows
    execute: Callable[[str], SandboxResult] = (
        execute_sql if not exec_kwargs else lambda sql: execute_sql(sql, **exec_kwargs)
    )
    started = time.monotonic()
    knowledge = knowledge_lookup(question, clarification) if knowledge_lookup is not None else None

    def generate(active_model: Any) -> Generation:
        knowledge_kwargs: dict[str, Any] = {"knowledge": knowledge} if knowledge is not None else {}
        return generate_sql(
            question, active_model, customer_unique_id=customer_unique_id,
            business_semantics=business_semantics, clarification=clarification,
            **knowledge_kwargs,
        )

    if planning_limits is not None and planning_usage is not None:
        state.transition(AgentPhase.GENERATING)
        elapsed_before = planning_usage.elapsed_s
        deadline = started + max(0, planning_limits.timeout_s - elapsed_before)
        planning_usage.elapsed_s += time.monotonic() - started
        planner_limits = planning_limits.model_copy(update={
            "timeout_s": planning_limits.timeout_s * (1 - FALLBACK_RESERVE_FRACTION),
        })
        previous = planning_usage.tokens() or {}
        trace = PlanningTrace()
        planned = plan_query(
            question, limits=planner_limits, usage=planning_usage, model=model,
            customer_unique_id=customer_unique_id, business_semantics=business_semantics,
            clarification=clarification, allow_clarification=allow_planning_clarification,
            knowledge=knowledge,
            statement_timeout_ms=min(DEFAULT_TIMEOUT_MS, statement_timeout_ms or DEFAULT_TIMEOUT_MS),
            max_rows=min(DEFAULT_MAX_ROWS, max_rows or DEFAULT_MAX_ROWS),
            on_execute=lambda: state.transition(AgentPhase.EXECUTING),
            trace=trace,
        )
        execution = planned.execution
        sql = planned.sql
        error = None if execution is not None else f"planning_{planned.reason}"
        knowledge_trace = knowledge.trace() if knowledge is not None else None
        tokens = {
            name: count - previous.get(name, 0)
            for name, count in (planning_usage.tokens() or {}).items()
        }
        fallback_trace = None
        if execution is None and planned.slot is None and not clarification_pending:
            fallback, fallback_trace = run_planning_fallback(
                question, model, generate=generate, state=state, deadline=deadline,
                execute=lambda sql: execute_sql(sql, **exec_kwargs, deadline=deadline),
                max_repairs=max(0, planning_limits.max_revisions - planning_usage.revisions),
                customer_unique_id=customer_unique_id, business_semantics=business_semantics,
                clarification=clarification, knowledge=knowledge,
            )
            planning_usage.revisions += fallback_trace["repair_count"]
            for field, count in (fallback_trace["tokens"] or {}).items():
                tokens[field] = tokens.get(field, 0) + count
            if fallback is not None and fallback.generation is not None:
                sql, execution, error = fallback.generation.sql, fallback.execution, fallback.error_code
                knowledge_trace = fallback.generation.knowledge or knowledge_trace
                if execution is not None and not execution.ok:
                    execution = replace(execution, error_message=None)
        elapsed = time.monotonic() - started
        planning_usage.elapsed_s = elapsed_before + elapsed
        return ClarifyTurn(
            turn=turn_no, asked_slot=asked_slot, options=options, answer=answer,
            sql=sql, execution_ok=execution is not None and execution.ok, ex=None, execution=execution,
            error_code=error, latency_s=elapsed, tokens=tokens if any(tokens.values()) else None,
            knowledge=knowledge_trace,
            planning_slot=planned.slot,
            planning=trace.finish(planned, planning_usage, fallback=fallback_trace),
        )

    runtime = run_turn(
        lambda: generate(model),
        execute=execute, state=state,
    )
    generation, pred = runtime.generation, runtime.execution
    return ClarifyTurn(
        turn=turn_no, asked_slot=asked_slot, options=options, answer=answer,
        sql=generation.sql if generation else "",
        execution_ok=pred.ok if pred is not None else False,
        ex=None, execution=pred, error_code=runtime.error_code,
        latency_s=runtime.latency_s,
        tokens=generation.tokens if generation else None,
        knowledge=(generation.knowledge if generation else knowledge.trace() if knowledge else None),
    )
