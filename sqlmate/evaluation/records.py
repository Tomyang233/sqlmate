"""评测轨迹、落盘记录与续跑还原；不执行生成或 SQL。"""
from __future__ import annotations

from typing import Any

from ..execution.sandbox import SandboxResult
from ..agent.planning.trace import trace_sql
from .adjudication.attribution import Attribution
from .artifacts import SCHEMA_VERSION, result_hash
from .dataset.dataset import EvalSample
from .results import EvalItem, expected_error_hit, first_attempt_attribution

MAX_RAW_CHARS = 4000

def build_attempt(
    attempt_no: int,
    sql: str,
    raw_output: str,
    pred: SandboxResult | None,
    ex: bool,
    latency_s: float,
    error_code: str | None = None,
    error_message: str | None = None,
    tokens: dict[str, int] | None = None,
    attribution: Attribution | None = None,
    knowledge: dict[str, Any] | None = None,
    planning: dict[str, Any] | None = None,
) -> dict[str, Any]:
    executed = pred is not None and pred.ok
    result_digest = ""
    row_count = 0
    truncated = False
    if pred is not None and pred.ok:
        result_digest = result_hash(pred.columns, pred.rows)
        row_count = pred.row_count
        truncated = pred.truncated

    return {
        "attempt": attempt_no,
        **({"knowledge": knowledge} if knowledge is not None else {}),
        **({"planning": planning} if planning is not None else {}),
        "sql": trace_sql(sql) if planning is not None else sql,
        "raw_output": raw_output[:MAX_RAW_CHARS],
        "raw_truncated": len(raw_output) > MAX_RAW_CHARS,
        "execution_ok": executed,
        "error_code": error_code if error_code is not None else (pred.error_code if pred else None),
        "error_message": error_message if error_message is not None else (pred.error_message if pred else None),
        "result_hash": result_digest,
        "row_count": row_count,
        "truncated": truncated,
        "ex": bool(ex),
        "latency_s": round(latency_s, 3),
        "tokens": tokens,
        "attribution": attribution.to_dict() if attribution is not None else None,
    }


def apply_clarify_meta(item: EvalItem, meta: dict[str, Any]) -> None:
    """把 ``clarify_block_meta`` 的结果写回 EvalItem。

    这样 summarize 与续跑恢复都只读 EvalItem，不另维护一份可能与落盘不一致的轨迹。
    """
    item.clarify_detection = meta.get("detection")
    item.oracle_outcome = meta.get("oracle_outcome")
    item.asked_slot = meta.get("asked_slot")
    item.terminated_reason = meta.get("terminated_reason")
    item.max_turns = meta.get("max_turns")


def _to_record(
    index: int,
    sample: EvalSample,
    item: EvalItem,
) -> dict[str, Any]:
    first_attempt = item.attempts[0] if item.attempts else None
    first_attribution = first_attempt_attribution(item)
    expected_error = (
        sample.expected_error if sample.expected_error is not None else item.expected_error
    )
    if first_attribution is None:
        first_attribution = {
            "label": None,
            "failure_type": None,
            "source": None,
            "detail": "",
            "evidence": {},
        }

    # final_turn 始终写入；max_turns 非空表示澄清 run，补检测 / oracle outcome /
    # 终止原因等轨迹字段（来源是 EvalItem）。单轮记录只有 final_turn，与旧格式兼容。
    clarify_block: dict[str, Any] = {"final_turn": item.final_turn}
    if item.max_turns is not None:
        clarify_block.update(
            {
                "detection": item.clarify_detection,
                "oracle_outcome": item.oracle_outcome,
                "asked_slot": item.asked_slot,
                "terminated_reason": item.terminated_reason,
                "max_turns": item.max_turns,
            }
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "index": index,
        "sample": {
            "id": sample.id,
            "question": sample.question,
            "category": sample.category,
            "difficulty": sample.difficulty,
            "split": sample.split,
            "scope": sample.scope,
            "customer_unique_id": sample.customer_unique_id,
            "expected_error": expected_error,
            "ambiguity_slot": sample.ambiguity.slot if sample.ambiguity else None,
            "tables": list(sample.tables),
            "operators": list(sample.operators),
            "semantics": [note.to_dict() for note in sample.semantics],
            "notes": sample.notes,
        },
        "gold": {
            "sql": sample.gold_sql,
            "result_hash": item.gold_result_hash,
            "row_count": item.gold_row_count,
            "truncated": item.gold_truncated,
        },
        "attempts": item.attempts,
        "first_attempt": first_attempt,
        "final": {
            "sql": item.predicted_sql,
            "ex": item.ex,
            "attempt_count": len(item.attempts),
            "error_code": item.error_code,
            "failure_type": item.failure_type,
            "expected_error_hit": expected_error_hit(item.error_code, expected_error),
        },
        # 多轮感知元数据：final_turn + （M2）检测 / oracle outcome / 终止原因。
        # 旧记录（M0/M1）无此键，item_from_record 缺省按 1 处理，保持兼容。
        "clarify": clarify_block,
        # M3 自修复轨迹：触发 / 停止原因 / 首轮错误码 / 恢复与 EX 修复标记 / 分层成本。
        # 非修复 run 为 None；旧记录无此键，item_from_record 还原为 None，保持兼容。
        "repair": item.repair,
        "attribution": first_attribution,
    }


def to_record(index: int, sample: EvalSample, item: EvalItem) -> dict[str, Any]:
    """公开记录序列化入口，供脚本与外部工具复用同构轨迹。

    内部等价于 ``_to_record``；单独暴露是为了让 scripts 不必直接引用私有函数，
    保持与正式 run 的 items.jsonl 记录格式完全一致。
    """
    return _to_record(index, sample, item)


def item_from_record(record: dict[str, Any]) -> EvalItem:
    """从 items.jsonl 记录还原 EvalItem，供续跑后重算完整汇总。

    终态执行字段（execution_ok / latency_s / result_truncated）按 ``clarify.final_turn``
    选取对应 attempt，**不默认取最后一次**——否则多轮回退（final_turn=1）会误取
    失败的澄清轮。旧记录无 ``clarify`` 键时缺省为 1，单轮下 attempts[0]==attempts[-1]，
    与历史行为完全一致。
    """
    sample = record.get("sample") or {}
    gold = record.get("gold") or {}
    attempts = record.get("attempts") or []
    final = record.get("final") or {}
    clarify = record.get("clarify") or {}
    first_attempt = attempts[0] if attempts else {}

    final_turn = 1
    raw_final_turn = clarify.get("final_turn")
    if raw_final_turn is not None and attempts:
        try:
            final_turn = int(raw_final_turn)
        except (TypeError, ValueError):
            final_turn = 1
        final_turn = max(1, min(final_turn, len(attempts)))
    final_attempt = attempts[final_turn - 1] if attempts else {}

    # 澄清轨迹字段：旧记录 / 单轮记录无这些键，全部还原为 None。
    raw_max_turns = clarify.get("max_turns")
    try:
        max_turns = int(raw_max_turns) if raw_max_turns is not None else None
    except (TypeError, ValueError):
        max_turns = None
    raw_detection = clarify.get("detection")
    detection = raw_detection if isinstance(raw_detection, dict) else None

    # 自修复轨迹：旧记录 / 非修复 run 无此键，还原为 None。
    raw_repair = record.get("repair")
    repair_block = raw_repair if isinstance(raw_repair, dict) else None

    # 多轮 run（澄清或自修复）的 item.latency_s / tokens 是各轮之和，
    # 续跑必须同样聚合，否则多轮记录的延迟与成本会比一次性运行少算。
    if max_turns is not None or repair_block is not None:
        latency_s = round(
            sum(float(attempt.get("latency_s") or 0.0) for attempt in attempts), 3
        )
        tokens: dict[str, int] | None = None
        for attempt in attempts:
            attempt_tokens = attempt.get("tokens")
            if not attempt_tokens:
                continue
            if tokens is None:
                tokens = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
            for key in tokens:
                tokens[key] += int(attempt_tokens.get(key) or 0)
    else:
        latency_s = float(final_attempt.get("latency_s") or 0.0)
        tokens = first_attempt.get("tokens") or None

    raw_attribution = record.get("attribution") or {}
    attribution = None
    if raw_attribution.get("label") or raw_attribution.get("failure_type"):
        attribution = Attribution(
            label=str(raw_attribution.get("label") or ""),
            failure_type=str(raw_attribution.get("failure_type") or "semantic"),
            source=str(raw_attribution.get("source") or "rule"),
            detail=str(raw_attribution.get("detail") or ""),
            evidence=raw_attribution.get("evidence") or {},
        )

    return EvalItem(
        id=str(sample.get("id") or ""),
        question=str(sample.get("question") or ""),
        gold_sql=str(gold.get("sql") or ""),
        category=str(sample.get("category") or ""),
        difficulty=sample.get("difficulty"),
        split=sample.get("split"),
        scope=str(sample.get("scope") or "global"),
        expected_error=sample.get("expected_error"),
        ambiguity_slot=sample.get("ambiguity_slot"),
        tables=tuple(sample.get("tables") or ()),
        operators=tuple(sample.get("operators") or ()),
        predicted_sql=str(final.get("sql") or ""),
        execution_ok=bool(final_attempt.get("execution_ok")),
        ex=bool(final.get("ex")),
        error_code=final.get("error_code"),
        latency_s=latency_s,
        tokens=tokens,
        result_truncated=bool(final_attempt.get("truncated")),
        failure_type=final.get("failure_type"),
        attribution=attribution,
        final_turn=final_turn,
        attempts=list(attempts),
        clarify_detection=detection,
        oracle_outcome=clarify.get("oracle_outcome"),
        asked_slot=clarify.get("asked_slot"),
        terminated_reason=clarify.get("terminated_reason"),
        max_turns=max_turns,
        repair=repair_block,
    )
