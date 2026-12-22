"""图状态与编解码：把首轮 / 结果对象转成可持久化的纯 JSON 结构。

checkpointer 只认可序列化数据；``ClarifyResult.to_dict()`` 不含执行结果行，
这里额外带上 ``execution``，保证恢复后在线入口仍能渲染结果表与图表。
``to_dict`` 未覆盖的检测内部字段（如 ``classifier_raw``）不参与续跑决策，
往返时按 ``to_dict`` 口径还原，不做额外保留。
"""

from __future__ import annotations

from dataclasses import asdict, replace
from typing import Any, TypedDict

from sqlmate.agent.clarify.detect import Candidate, DetectionResult, DivergentPair
from sqlmate.agent.clarify.loop import ClarifyResult, ClarifyTurn, FirstTurn
from sqlmate.agent.clarify.protocol import (
    ClarificationOption,
    ClarificationQuestion,
    parse_question,
)
from sqlmate.agent.state import AgentPhase
from sqlmate.agent.planning import PlanningUsage
from sqlmate.execution.sandbox import SandboxResult


class GraphState(TypedDict, total=False):
    """在线会话图状态；``session_id`` 由 LangGraph 的 ``thread_id`` 承接。"""

    question: str
    customer_unique_id: str | None
    business_semantics: bool
    max_turns: int
    statement_timeout_ms: int | None
    max_rows: int | None
    planning_limits: dict[str, Any] | None
    first: dict[str, Any]
    result: dict[str, Any] | None


def encode_execution(execution: SandboxResult | None) -> dict[str, Any] | None:
    return execution.to_dict() if execution is not None else None


def decode_execution(payload: dict[str, Any] | None) -> SandboxResult | None:
    if payload is None:
        return None
    return SandboxResult(
        ok=payload["ok"],
        columns=list(payload["columns"]),
        rows=[tuple(row) for row in payload["rows"]],
        row_count=payload["row_count"],
        truncated=payload["truncated"],
        elapsed_ms=payload["elapsed_ms"],
        error_code=payload["error_code"],
        error_message=payload["error_message"],
    )


def encode_turn(turn: ClarifyTurn) -> dict[str, Any]:
    payload = turn.to_dict()
    payload["execution"] = encode_execution(turn.execution)
    if turn.planning is not None:
        payload["planning"] = turn.planning
    return payload


def decode_turn(payload: dict[str, Any]) -> ClarifyTurn:
    return ClarifyTurn(
        turn=payload["turn"],
        asked_slot=payload["asked_slot"],
        options=tuple(ClarificationOption(**option) for option in payload["options"]),
        answer=payload["answer"],
        sql=payload["sql"],
        execution_ok=payload["execution_ok"],
        ex=payload["ex"],
        error_code=payload["error_code"],
        latency_s=payload["latency_s"],
        tokens=payload["tokens"],
        execution=decode_execution(payload.get("execution")),
        knowledge=payload.get("knowledge"),
        planning=payload.get("planning"),
    )


def encode_detection(detection: DetectionResult | None) -> dict[str, Any] | None:
    return detection.to_dict() if detection is not None else None


def decode_detection(payload: dict[str, Any] | None) -> DetectionResult | None:
    if payload is None:
        return None
    return DetectionResult(
        slot=payload["slot"],
        candidates=tuple(
            Candidate(
                option_id=candidate["option_id"],
                sql=candidate["sql"],
                result=SandboxResult(
                    ok=candidate["execution_ok"],
                    error_code=candidate["error_code"],
                    row_count=candidate["row_count"],
                ),
                latency_s=candidate["latency_s"],
                tokens=candidate["tokens"],
            )
            for candidate in payload["candidates"]
        ),
        divergent=payload["divergent"],
        divergent_pairs=tuple(
            DivergentPair(**pair) for pair in payload["divergent_pairs"]
        ),
        reason=payload["reason"],
        calls=payload["calls"],
        latency_s=payload["latency_s"],
        tokens=payload["tokens"],
    )


def encode_question(question: ClarificationQuestion | None) -> dict[str, Any] | None:
    if question is None:
        return None
    return {
        "slot": question.slot,
        "question": question.question,
        "options": [option.to_dict() for option in question.options],
        "default_option_id": question.default_option_id,
    }


def decode_question(payload: dict[str, Any] | None) -> ClarificationQuestion | None:
    if payload is None:
        return None
    question = parse_question(payload)
    return replace(question, options=tuple(
        replace(option, sources=tuple(raw.get("sources", ())))
        for option, raw in zip(question.options, payload["options"], strict=True)
    ))


def encode_result(result: ClarifyResult) -> dict[str, Any]:
    payload = result.to_dict()
    # 覆盖 turns：在 to_dict 基础上补 execution，供恢复后渲染结果
    payload["turns"] = [encode_turn(turn) for turn in result.turns]
    return payload


def decode_result(payload: dict[str, Any]) -> ClarifyResult:
    return ClarifyResult(
        question=payload["question"],
        turns=tuple(decode_turn(turn) for turn in payload["turns"]),
        final_turn=payload["final_turn"],
        detection=decode_detection(payload["detection"]),
        business_semantics=payload["business_semantics"],
        max_turns=payload["max_turns"],
        terminated_reason=payload["terminated_reason"],
        state_history=tuple(AgentPhase(phase) for phase in payload["state_history"]),
    )


def encode_first(first: FirstTurn, *, phases: tuple[AgentPhase, ...]) -> dict[str, Any]:
    """首轮载荷：``phases`` 记录首轮段状态轨迹，续跑合并成完整 state_history。"""
    return {
        "detection": encode_detection(first.detection),
        "turn": encode_turn(first.turn),
        "question": encode_question(first.question),
        "result": encode_result(first.result) if first.result is not None else None,
        "phases": [phase.value for phase in phases],
        **({"planning_usage": asdict(first.planning_usage)} if first.planning_usage is not None else {}),
    }


def decode_first(payload: dict[str, Any]) -> FirstTurn:
    result = payload["result"]
    return FirstTurn(
        detection=decode_detection(payload["detection"]),
        turn=decode_turn(payload["turn"]),
        question=decode_question(payload["question"]),
        result=decode_result(result) if result is not None else None,
        planning_usage=PlanningUsage(**payload["planning_usage"]) if "planning_usage" in payload else None,
    )
