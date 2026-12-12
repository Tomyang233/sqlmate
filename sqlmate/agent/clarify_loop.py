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
from dataclasses import dataclass
from typing import Any, Callable

from ..evaluation.adjudication.compare import compare_result_sets
from ..execution.sandbox import SandboxResult, execute_sql
from .clarify import (
    ClarificationOption,
    ClarificationQuestion,
    ClarificationSlot,
    build_question,
)
from .detect import DetectionResult, detect_ambiguity
from .generate import Generation, generate_sql

CLARIFY_LOOP_VERSION = "v1"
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
    ex: bool | None  # None 表示未提供 gold 或 gold 失败，无法判定
    error_code: str | None
    latency_s: float
    tokens: dict[str, int] | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "turn": self.turn,
            "asked_slot": self.asked_slot,
            "options": [
                {"id": o.id, "label": o.label, "interpretation": o.interpretation}
                for o in self.options
            ],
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
        }


def run_clarification(
    question: str,
    *,
    answer_callback: AnswerCallback,
    gold_result: SandboxResult | None = None,
    sql_model: Any | None = None,
    fast_model: Any | None = None,
    business_semantics: bool = True,
    customer_unique_id: str | None = None,
    max_turns: int = MAX_TURNS,
) -> ClarifyResult:
    """跑一轮澄清编排：先检测，命中则追问并重生成，否则走基线。

    ``answer_callback`` 接收协议问题，返回选项 id；返回 None / 抛异常 / 返回
    非法 id 都视为弃权，保守降级为不追问。``gold_result`` 仅用于判 EX，
    为 None 时所有轮次 ``ex`` 为 None（调用方负责判分）。
    """
    if max_turns < 1:
        raise ValueError("max_turns 必须 >= 1")

    turns: list[ClarifyTurn] = []

    # 1. 检测歧义；任何异常降级为不追问（detection=None）
    detection: DetectionResult | None
    try:
        detection = detect_ambiguity(
            question,
            classifier=fast_model,
            sql_model=sql_model,
            business_semantics=business_semantics,
            customer_unique_id=customer_unique_id,
        )
    except Exception:
        detection = None

    should_clarify = detection is not None and detection.should_clarify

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
        gold_result=gold_result,
    )
    turns.append(base_turn)
    final_turn = 1

    if not should_clarify or detection is None:
        return ClarifyResult(
            question=question,
            turns=tuple(turns),
            final_turn=final_turn,
            detection=detection,
            business_semantics=business_semantics,
            max_turns=max_turns,
            terminated_reason=TERM_NO_CLARIFY,
        )

    # 3. 达到轮次上限（如 max_turns=1 的消融）→ 不澄清
    if len(turns) >= max_turns:
        return ClarifyResult(
            question=question,
            turns=tuple(turns),
            final_turn=final_turn,
            detection=detection,
            business_semantics=business_semantics,
            max_turns=max_turns,
            terminated_reason=TERM_MAX_TURNS,
        )

    slot = detection.slot
    if slot is None:
        # should_clarify 为 True 时 slot 必有值；防御性兜底
        return ClarifyResult(
            question=question,
            turns=tuple(turns),
            final_turn=final_turn,
            detection=detection,
            business_semantics=business_semantics,
            max_turns=max_turns,
            terminated_reason=TERM_DEGRADED,
        )

    question_obj = build_question(slot)

    # 用户作答：异常 / None / 非法 id 一律视为弃权
    answer: str | None = None
    try:
        answer = answer_callback(question_obj)
    except Exception:
        answer = None

    selected = (
        next((o for o in question_obj.options if o.id == answer), None)
        if answer is not None
        else None
    )
    if selected is None:
        return ClarifyResult(
            question=question,
            turns=tuple(turns),
            final_turn=final_turn,
            detection=detection,
            business_semantics=business_semantics,
            max_turns=max_turns,
            terminated_reason=TERM_DEGRADED,
        )

    # 4. 澄清后重生成（turn 2）
    clarification = (
        f"{selected.interpretation}。"
        "只按该口径解释问题，输出列与问题要求保持一致，不要额外增加列。"
    )
    clar_turn = _generate_turn(
        turn_no=2,
        question=question,
        model=sql_model,
        asked_slot=slot,
        options=question_obj.options,
        answer=answer,
        clarification=clarification,
        business_semantics=business_semantics,
        customer_unique_id=customer_unique_id,
        gold_result=gold_result,
    )
    turns.append(clar_turn)

    if clar_turn.execution_ok:
        final_turn = 2
        terminated = TERM_CLARIFIED
    else:
        # 澄清生成执行失败 → 保守回退基线，不让澄清把正确答案搞砸
        final_turn = 1
        terminated = TERM_DEGRADED

    return ClarifyResult(
        question=question,
        turns=tuple(turns),
        final_turn=final_turn,
        detection=detection,
        business_semantics=business_semantics,
        max_turns=max_turns,
        terminated_reason=terminated,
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
    gold_result: SandboxResult | None,
) -> ClarifyTurn:
    """生成一轮 SQL、执行并判 EX；生成异常记为 llm_error 轮。"""
    started = time.perf_counter()
    try:
        generation: Generation = generate_sql(
            question,
            model,
            customer_unique_id=customer_unique_id,
            business_semantics=business_semantics,
            clarification=clarification,
        )
    except Exception as exc:  # 生成调用失败不阻断，记为失败轮
        latency = time.perf_counter() - started
        return ClarifyTurn(
            turn=turn_no,
            asked_slot=asked_slot,
            options=options,
            answer=answer,
            sql="",
            execution_ok=False,
            ex=_judge_ex(_failed_placeholder(), gold_result),
            error_code=f"llm_error: {type(exc).__name__}",
            latency_s=latency,
            tokens=None,
        )

    pred = execute_sql(generation.sql)
    return ClarifyTurn(
        turn=turn_no,
        asked_slot=asked_slot,
        options=options,
        answer=answer,
        sql=generation.sql,
        execution_ok=pred.ok,
        ex=_judge_ex(pred, gold_result),
        error_code=None if pred.ok else pred.error_code,
        latency_s=generation.latency_s,
        tokens=generation.tokens,
    )


def _judge_ex(pred: SandboxResult, gold: SandboxResult | None) -> bool | None:
    """判 EX；gold 缺失或失败时返回 None（上层处理 gold_error）。"""
    if gold is None or not gold.ok:
        return None
    if not pred.ok:
        return False
    return compare_result_sets(gold.columns, gold.rows, pred.columns, pred.rows).equal


def _failed_placeholder() -> SandboxResult:
    """生成异常时构造一个失败占位结果，仅用于判 EX（必为 False/None）。"""
    return SandboxResult(ok=False, error_code="llm_error", error_message="")
