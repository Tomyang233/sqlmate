"""M2 单题适配（阶段 4.3.2）：把澄清编排结果转成评测项 EvalItem。

边界（plan.md 4.3.2）：
- 只做单题内存转换（``ClarifyResult → EvalItem``）与单题入口；
- 不接 CLI 批量（4.3.3）、不落盘 ``clarify`` 元数据块（4.3.3）、不改 ``summarize``（4.3.4）；
- 生成链路不读 gold 标注：``UserSimulator`` 在此模块实例化，但 ``run_clarification``
  的生成路径仍只消费选项 id，与 4.0 / 4.2 无泄漏边界一致。

转换约定：
- ``turns`` 单向映射为 ``attempts``，turn 1 → ``attempts[0]``；
- ``first_attempt`` 固定取 turn 1（``attempts[0]``），失败归因分布取首轮；
- ``EvalItem`` 顶层（``predicted_sql`` / ``ex`` / ``execution_ok`` / ``error_code`` /
  ``failure_type``）按 ``final_turn`` 选取对应轮，**不得默认取最后一次 attempt**；
- 回退场景（澄清轮执行失败 / 生成异常）``final_turn=1``，顶层来自首轮。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable

from sqlmate.agent.knowledge_context import KnowledgeLookup
from sqlmate.agent.planning.loop import PlanningLimits
from sqlmate.agent.clarify.protocol import (
    CLARIFICATION_PROTOCOL_VERSION,
    clarification_protocol_hash,
)
from sqlmate.agent.clarify.loop import (
    MAX_TURNS,
    CLARIFY_LOOP_VERSION,
    ClarifyResult,
    ClarifyTurn,
    run_clarification,
)
from ...execution.sandbox import SandboxResult, execute_sql
from ..adjudication.attribution import Attribution, attribute_semantic
from ..artifacts import result_hash
from .clarify_oracle import (
    INTENT_MAPPING_VERSION,
    intent_mapping_hash,
)
from ..adjudication.compare import compare_result_sets
from ..dataset.dataset import EvalSample
from ..results import EvalItem
from ..records import build_attempt
from .user_simulator import USER_SIMULATOR_VERSION, UserSimulator

CLARIFY_EVAL_VERSION = "v2"

# attempt 编号从 1 开始，与 turn 编号一致
_FIRST_ATTEMPT_NO = 1


def _execute_cached(cache: dict[str, SandboxResult], sql: str) -> SandboxResult:
    if sql not in cache:
        cache[sql] = execute_sql(sql)
    return cache[sql]


def _sum_tokens(turns: tuple[ClarifyTurn, ...]) -> dict[str, int] | None:
    total = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    seen = False
    for turn in turns:
        if not turn.tokens:
            continue
        seen = True
        for key in total:
            total[key] += int(turn.tokens.get(key) or 0)
    return total if seen else None


def _turn_to_attempt(
    sample: EvalSample,
    gold: SandboxResult,
    turn: ClarifyTurn,
    *,
    execute: Callable[[str], SandboxResult],
) -> tuple[dict[str, Any], Attribution | None, str | None]:
    """把单轮轨迹转成一个 attempt，返回 (attempt, attribution, failure_type)。

    attempt 的 ``error_code`` / ``result_*`` 是该轮真实执行事实；顶层终态直接从
    ``attempts[final_turn-1]`` 读取，结构上保证「顶层 == 实际采用轮」。
    """
    ex = False

    if not turn.sql:
        # 生成异常：run_clarification 已记 llm_error，无 SQL 可执行
        attribution = Attribution(
            label=turn.error_code or "llm_error",
            failure_type="generation",
            source="llm",
            detail=turn.error_code or "",
        )
        attempt = build_attempt(
            turn.turn,
            "",
            "",
            None,
            ex,
            turn.latency_s,
            error_code=turn.error_code,
            tokens=turn.tokens,
            attribution=attribution,
            knowledge=turn.knowledge,
            planning=turn.planning,
        )
        return attempt, attribution, "generation"

    pred = turn.execution if turn.execution is not None else execute(turn.sql)
    attribution: Attribution | None = None
    failure_type: str | None = None
    error_code: str | None = turn.error_code
    error_message: str | None = None

    if not pred.ok:
        attribution = Attribution(
            label=pred.error_code or "execution_error",
            failure_type="execution",
            source="sandbox",
            detail=pred.error_message or "",
        )
        failure_type = "execution"
        error_code = pred.error_code
        error_message = pred.error_message
    elif not gold.ok:
        # gold 失败时 turn 本身执行成功（error_code 为 None），错误码需由 gold 推导
        label = f"gold_error: {gold.error_code}"
        attribution = Attribution(
            label=label,
            failure_type="gold",
            source="sandbox",
            detail=gold.error_message or "",
        )
        failure_type = "gold"
        error_code = label
        error_message = gold.error_message
    else:
        comparison = compare_result_sets(gold.columns, gold.rows, pred.columns, pred.rows)
        ex = comparison.equal
        if not comparison.equal:
            failure_type = "semantic"
            attribution = attribute_semantic(
                sample,
                turn.sql,
                pred_result=pred,
                compare_reason=comparison.reason,
                execute=execute,
            )

    attempt = build_attempt(
        turn.turn,
        turn.sql,
        "",
        pred,
        ex,
        turn.latency_s,
        error_code=error_code,
        error_message=error_message,
        tokens=turn.tokens,
        attribution=attribution,
        knowledge=turn.knowledge,
        planning=turn.planning,
    )
    return attempt, attribution, failure_type


def clarify_result_to_eval_item(
    sample: EvalSample,
    gold: SandboxResult,
    result: ClarifyResult,
    *,
    execute: Callable[[str], SandboxResult],
) -> EvalItem:
    """把澄清编排结果转成 EvalItem。

    - ``attempts`` 与 ``turns`` 一一对应、同序，turn 1 = ``attempts[0]``；
    - 顶层字段（SQL / EX / 执行状态 / 错误码 / 终态失败类型）取自 ``final_turn``
      对应轮，**不默认取最后一轮**；
    - 顶层 ``attribution`` 固定取首轮（失败分布的唯一来源，与现有约定一致）。
    """
    if not result.turns:
        raise ValueError("ClarifyResult.turns 不能为空")

    common: dict[str, Any] = {
        "id": sample.id,
        "question": sample.question,
        "gold_sql": sample.gold_sql,
        "category": sample.category,
        "difficulty": sample.difficulty,
        "split": sample.split,
        "scope": sample.scope,
        "expected_error": sample.expected_error,
        "ambiguity_slot": sample.ambiguity.slot if sample.ambiguity else None,
        "tables": sample.tables,
        "operators": sample.operators,
        "gold_result_hash": result_hash(gold.columns, gold.rows) if gold.ok else "",
        "gold_row_count": gold.row_count if gold.ok else 0,
        "gold_truncated": gold.truncated if gold.ok else False,
    }

    attempts: list[dict[str, Any]] = []
    first_attribution: Attribution | None = None
    final_failure_type: str | None = None

    for turn in result.turns:
        attempt, attribution, failure_type = _turn_to_attempt(
            sample, gold, turn, execute=execute
        )
        attempts.append(attempt)
        if turn.turn == _FIRST_ATTEMPT_NO:
            first_attribution = attribution
        if turn.turn == result.final_turn:
            final_failure_type = failure_type

    if not (1 <= result.final_turn <= len(attempts)):
        raise IndexError(f"final_turn={result.final_turn} 不在 turns 中")

    # 顶层终态字段直接取自 final_turn 对应的 attempt，结构上保证「顶层 == 实际采用轮」，
    # 回退场景（final_turn=1 而 attempts 有 2 轮）也不会误取最后一次 attempt。
    final_attempt = attempts[result.final_turn - 1]

    return EvalItem(
        **common,
        predicted_sql=str(final_attempt["sql"]),
        execution_ok=bool(final_attempt["execution_ok"]),
        ex=bool(final_attempt["ex"]),
        error_code=final_attempt.get("error_code"),
        latency_s=round(sum(attempt["latency_s"] for attempt in attempts), 3),
        result_hash=str(final_attempt.get("result_hash") or ""),
        result_row_count=int(final_attempt.get("row_count") or 0),
        result_truncated=bool(final_attempt.get("truncated")),
        failure_type=final_failure_type,
        attribution=first_attribution,  # 失败分布取首轮，与 first_attempt_attribution 一致
        tokens=_sum_tokens(result.turns),
        final_turn=result.final_turn,  # 落盘进 clarify.final_turn，续跑还原时按此选轮
        attempts=attempts,
    )


def evaluate_one_clarified(
    sample: EvalSample,
    gold_cache: dict[str, SandboxResult],
    sql_model: Any | None = None,
    fast_model: Any | None = None,
    *,
    business_semantics: bool = True,
    max_turns: int = MAX_TURNS,
    knowledge_lookup: KnowledgeLookup | None = None,
    planning_limits: PlanningLimits | None = None,
) -> tuple[EvalItem, ClarifyResult, UserSimulator]:
    """单题澄清入口：跑编排循环并转换成 EvalItem。

    返回 ``(EvalItem, ClarifyResult, UserSimulator)``：
    - ``EvalItem`` 是 4.3.2 交付的转换结果（attempts / 终态均按 final_turn）；
    - ``ClarifyResult`` 与 ``UserSimulator`` 供 4.3.3 落盘 ``clarify`` 元数据块
      （检测、oracle outcome、final_turn、终止原因）读取，4.3.2 不使用。

    M2+M3 组合不在此层实现：runner 在本函数返回后追加 M3 修复，避免
    clarify 模块反向依赖 single_case（见 tests/unit/test_evaluation_boundaries.py）。
    """
    if sample.gold_sql not in gold_cache:
        gold_cache[sample.gold_sql] = execute_sql(sample.gold_sql)
    gold = gold_cache[sample.gold_sql]

    simulator = UserSimulator(sample)
    identity = sample.customer_unique_id if sample.scope == "customer" else None
    pred_cache: dict[str, SandboxResult] = {}
    optional_kwargs: dict[str, Any] = {}
    if knowledge_lookup is not None:
        optional_kwargs["knowledge_lookup"] = knowledge_lookup
    if planning_limits is not None:
        optional_kwargs["planning_limits"] = planning_limits

    clarify_result = run_clarification(
        sample.question,
        answer_callback=simulator,
        sql_model=sql_model,
        fast_model=fast_model,
        business_semantics=business_semantics,
        customer_unique_id=identity,
        max_turns=max_turns,
        **optional_kwargs,
    )

    item = clarify_result_to_eval_item(
        sample,
        gold,
        clarify_result,
        execute=lambda sql: _execute_cached(pred_cache, sql),
    )
    # EX 仅在评测完成后标注，运行节点与选答从不读取它。
    clarify_result = replace(clarify_result, turns=tuple(
        replace(turn, ex=bool(attempt["ex"]))
        for turn, attempt in zip(clarify_result.turns, item.attempts)
    ))
    return item, clarify_result, simulator


def clarify_run_meta(clarify: bool, max_turns: int) -> dict[str, Any]:
    """构造 run.json 中的 ``clarify`` 配置块（运行级别，续跑时逐项校验）。

    关闭时各版本 / hash 字段为 None，保证 A0 / A1 / M0 单轮 run 与 M2 澄清 run
    在 run.json 上可区分；开启时锁定循环 / 适配 / 模拟器 / 协议 / 意图映射的
    版本与 hash，改协议必须升级版本并另起 run（与 ``clarification_protocol_hash``
    的设计约束一致）。
    """
    if not clarify:
        return {
            "enabled": False,
            "max_turns": None,
            "loop_version": None,
            "eval_version": None,
            "simulator_version": None,
            "protocol_version": None,
            "protocol_hash": None,
            "intent_mapping_version": None,
            "intent_mapping_hash": None,
        }
    return {
        "enabled": True,
        "max_turns": max_turns,
        "loop_version": CLARIFY_LOOP_VERSION,
        "eval_version": CLARIFY_EVAL_VERSION,
        "simulator_version": USER_SIMULATOR_VERSION,
        "protocol_version": CLARIFICATION_PROTOCOL_VERSION,
        "protocol_hash": clarification_protocol_hash(),
        "intent_mapping_version": INTENT_MAPPING_VERSION,
        "intent_mapping_hash": intent_mapping_hash(),
    }


def clarify_block_meta(
    result: ClarifyResult, simulator: UserSimulator
) -> dict[str, Any]:
    """构造 items.jsonl 单条记录的 ``clarify`` 元数据块（轨迹级）。

    ``attempts`` 仍是 SQL / EX / 执行结果的唯一事实源；这里只补检测、oracle
    作答 outcome、问到的槽位与终止原因，供 4.3.4 汇总与逐题复核读取。
    ``final_turn`` 由 ``_to_record`` 统一写入（来自 EvalItem），此处不重复。
    """
    asked_slot = None
    for turn in reversed(result.turns):
        if turn.asked_slot is not None:
            asked_slot = turn.asked_slot
            break
    return {
        "detection": (
            result.detection.to_dict() if result.detection is not None else None
        ),
        "oracle_outcome": simulator.last_outcome,
        "asked_slot": asked_slot,
        "terminated_reason": result.terminated_reason,
        "max_turns": result.max_turns,
    }


__all__ = [
    "CLARIFY_EVAL_VERSION",
    "clarify_block_meta",
    "clarify_result_to_eval_item",
    "clarify_run_meta",
    "evaluate_one_clarified",
]
