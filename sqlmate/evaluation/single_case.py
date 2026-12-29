"""单轮单题评测：生成、沙箱执行、EX 裁决与语义归因。"""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import partial
from typing import Any

from ..agent.generate import Generation, generate_sql
from ..agent.knowledge_context import KnowledgeLookup, TurnKnowledge
from sqlmate.agent.repair.protocol import MAX_REPAIRS, repair_sql
from sqlmate.agent.repair.loop import run_repair
from ..agent.turn import run_turn
from ..execution.sandbox import SandboxResult, execute_sql
from .adjudication.attribution import Attribution, attribute_semantic
from .adjudication.compare import compare_result_sets
from .artifacts import result_hash
from .dataset.dataset import EvalSample
from .records import MAX_RAW_CHARS, build_attempt
from .results import EvalItem

def _cached_execute(cache: dict[str, SandboxResult], sql: str) -> SandboxResult:
    """按 SQL 缓存沙箱结果，候选 SQL 复用时避免重复执行。"""
    if sql not in cache:
        cache[sql] = execute_sql(sql)
    return cache[sql]


@dataclass
class RepairOutcome:
    attempts: list[dict[str, Any]]
    selected_index: int
    selected_generation: Generation | None
    selected_pred: SandboxResult | None
    selected_ex: bool
    selected_compare_reason: str | None
    selected_attribution: Attribution | None
    stop_reason: str
    repair_count: int


def _repair_attempt_attribution(pred: SandboxResult) -> Attribution:
    return Attribution(
        label=pred.error_code or "execution_error",
        failure_type="execution",
        source="sandbox",
        detail=pred.error_message or "",
    )


_TOKEN_KEYS = ("input_tokens", "output_tokens", "total_tokens")


def _sum_token_dicts(parts: list[dict[str, int] | None]) -> dict[str, int] | None:
    total = {key: 0 for key in _TOKEN_KEYS}
    any_present = False
    for tokens in parts:
        if not tokens:
            continue
        any_present = True
        for key in _TOKEN_KEYS:
            total[key] += int(tokens.get(key) or 0)
    return total if any_present else None


def _repair_cost_block(attempts: list[dict[str, Any]]) -> dict[str, Any]:
    """按 attempts 拆分首轮 / 修复轮 / 总成本，供 repair 块落盘与续跑复用。"""
    first = attempts[0] if attempts else {}
    repair_attempts = attempts[1:]
    first_tokens = first.get("tokens")
    first_latency = float(first.get("latency_s") or 0.0)
    repair_tokens = _sum_token_dicts([a.get("tokens") for a in repair_attempts])
    repair_latency = sum(float(a.get("latency_s") or 0.0) for a in repair_attempts)
    total_tokens = _sum_token_dicts([first_tokens, repair_tokens])
    total_latency = first_latency + repair_latency
    return {
        "tokens": {
            "first": first_tokens,
            "repair": repair_tokens,
            "total": total_tokens,
        },
        "latency_s": {
            "first": round(first_latency, 3),
            "repair": round(repair_latency, 3),
            "total": round(total_latency, 3),
        },
    }


def _build_repair_meta(
    attempts: list[dict[str, Any]],
    *,
    triggered: bool,
    repair_count: int,
    stop_reason: str,
    initial_error_code: str | None,
    recovered: bool,
    ex_repaired: bool,
) -> dict[str, Any]:
    return {
        "triggered": triggered,
        "repair_count": repair_count,
        "stop_reason": stop_reason,
        "initial_error_code": initial_error_code,
        "recovered": recovered,
        "ex_repaired": ex_repaired,
        **_repair_cost_block(attempts),
    }


def _not_triggered_repair_meta(attempts: list[dict[str, Any]]) -> dict[str, Any]:
    """修复开关打开但首轮未进入沙箱失败分支时的占位块。"""
    return _build_repair_meta(
        attempts,
        triggered=False,
        repair_count=0,
        stop_reason="not_triggered",
        initial_error_code=None,
        recovered=False,
        ex_repaired=False,
    )


def _run_repair_loop(
    sample: EvalSample,
    model: Any | None,
    customer_unique_id: str | None,
    business_semantics: bool,
    gold: SandboxResult,
    gold_cache: dict[str, SandboxResult],
    *,
    failed_sql: str,
    error_code: str | None,
    error_message: str | None,
    max_repairs: int,
    start_attempt_no: int = 2,
    knowledge: TurnKnowledge | None = None,
    knowledge_already_recorded: bool = False,
) -> RepairOutcome:
    """评测适配：运行内核完成选答后，再计算 EX 与归因。"""
    reused = replace(knowledge, reused=True) if knowledge is not None else None
    result = run_repair(
        sample.question, model, customer_unique_id,
        business_semantics=business_semantics,
        failed_sql=failed_sql, error_code=error_code, error_message=error_message,
        max_repairs=max_repairs, start_attempt_no=start_attempt_no,
        generate=partial(repair_sql, knowledge=reused) if reused is not None else repair_sql,
        execute=lambda sql: _cached_execute(gold_cache, sql),
    )
    attempts: list[dict[str, Any]] = []
    selected_ex = False
    selected_compare_reason = None
    selected_attribution = None
    for position, turn in enumerate(result.attempts):
        generation, pred = turn.generation, turn.execution
        trace = None
        if knowledge is not None:
            lookup = reused if knowledge_already_recorded or position > 0 else knowledge
            citations = tuple((generation.knowledge or {}).get("citations", ())) if generation else ()
            trace = lookup.trace(citations) if lookup is not None else None
        ex = False
        comparison_reason = None
        attribution = None
        if pred is None:
            attribution = Attribution(
                label=turn.error_code or "generation_error", failure_type="generation",
                source="rule" if turn.error_code == "repeated_sql" else "llm",
                detail="修复 SQL 与上一失败轮相同" if turn.error_code == "repeated_sql" else (turn.error_message or ""),
            )
        elif not pred.ok:
            attribution = _repair_attempt_attribution(pred)
        elif gold.ok and generation is not None:
            comparison = compare_result_sets(gold.columns, gold.rows, pred.columns, pred.rows)
            ex, comparison_reason = comparison.equal, comparison.reason
            if not ex:
                attribution = attribute_semantic(
                    sample, generation.sql, pred_result=pred,
                    compare_reason=comparison_reason,
                    execute=lambda sql: _cached_execute(gold_cache, sql),
                )
        attempts.append(build_attempt(
            turn.number, generation.sql if generation else "", generation.raw if generation else "",
            pred, ex, generation.latency_s if generation else 0.0,
            error_code=turn.error_code, error_message=turn.error_message,
            tokens=generation.tokens if generation else None, attribution=attribution,
            knowledge=trace,
        ))
        if turn is result.selected:
            selected_ex = ex
            selected_compare_reason = comparison_reason
            selected_attribution = attribution
    selected = result.selected
    return RepairOutcome(
        attempts=attempts,
        selected_index=selected.number if selected else 1,
        selected_generation=selected.generation if selected else None,
        selected_pred=selected.execution if selected else None,
        selected_ex=selected_ex,
        selected_compare_reason=selected_compare_reason,
        selected_attribution=selected_attribution,
        stop_reason=result.stop_reason,
        repair_count=len(result.attempts),
    )


def _combined_cost_block(
    pre_tokens: dict[str, int] | None,
    pre_latency: float,
    repair_attempts: list[dict[str, Any]],
) -> dict[str, Any]:
    """组合路径（M2 澄清 → M3 修复）的分层成本。

    与 ``_repair_cost_block`` 的区别：澄清 run 的 attempts 里除首轮外还有澄清轮，
    所以修复轮成本只能按「修复尝试子集」算；非修复部分整体记到 ``first``，
    保证 ``total`` 与 ``item.tokens`` / ``item.latency_s`` 一致且不重复计费。
    """
    repair_tokens = _sum_token_dicts([a.get("tokens") for a in repair_attempts])
    total_tokens = _sum_token_dicts([pre_tokens, repair_tokens])
    repair_latency = sum(float(a.get("latency_s") or 0.0) for a in repair_attempts)
    total_latency = pre_latency + repair_latency
    return {
        "tokens": {
            "first": pre_tokens,
            "repair": repair_tokens,
            "total": total_tokens,
        },
        "latency_s": {
            "first": round(pre_latency, 3),
            "repair": round(repair_latency, 3),
            "total": round(total_latency, 3),
        },
    }


def _not_triggered_combined_meta(item: EvalItem) -> dict[str, Any]:
    """组合路径未触发时的占位块：非修复成本整体计入 first，repair 层为 0。"""
    return {
        "triggered": False,
        "repair_count": 0,
        "stop_reason": "not_triggered",
        "initial_error_code": None,
        "recovered": False,
        "ex_repaired": False,
        **_combined_cost_block(item.tokens, item.latency_s, []),
    }


def repair_after_clarify(
    item: EvalItem,
    sample: EvalSample,
    gold_cache: dict[str, SandboxResult],
    pred_cache: dict[str, SandboxResult],
    model: Any | None,
    *,
    customer_unique_id: str | None,
    business_semantics: bool,
    max_repairs: int = MAX_REPAIRS,
    knowledge_lookup: KnowledgeLookup | None = None,
) -> EvalItem:
    """M2 澄清收尾后，对终态执行失败做 M3 有界修复并返回替换后的 EvalItem。

    只在「被采用的澄清轮本身沙箱执行失败」时触发：
    - 生成异常（无 SQL）或执行成功（含语义错误）都不触发，保持 M3 边界；
    - 修复轮接在澄清 attempts 之后，``final_turn`` 随采用轮更新，
      使续跑 ``item_from_record`` 按同一轮还原终态，M2/M3 不互相覆盖。
    """
    if sample.gold_sql not in gold_cache:
        gold_cache[sample.gold_sql] = execute_sql(sample.gold_sql)
    gold = gold_cache[sample.gold_sql]

    if not item.predicted_sql:
        return replace(item, repair=_not_triggered_combined_meta(item))

    failed = _cached_execute(pred_cache, item.predicted_sql)
    if failed.ok:
        return replace(item, repair=_not_triggered_combined_meta(item))

    start_attempt_no = len(item.attempts) + 1
    outcome = _run_repair_loop(
        sample,
        model,
        customer_unique_id,
        business_semantics,
        gold,
        gold_cache,
        failed_sql=item.predicted_sql,
        error_code=failed.error_code,
        error_message=failed.error_message,
        max_repairs=max_repairs,
        start_attempt_no=start_attempt_no,
        knowledge=knowledge_lookup(sample.question) if knowledge_lookup is not None else None,
    )
    attempts = [*item.attempts, *outcome.attempts]
    cost = _combined_cost_block(item.tokens, item.latency_s, outcome.attempts)
    repair_meta = {
        "triggered": True,
        "repair_count": outcome.repair_count,
        "stop_reason": outcome.stop_reason,
        "initial_error_code": failed.error_code,
        "recovered": outcome.selected_pred is not None and outcome.selected_pred.ok,
        "ex_repaired": outcome.selected_ex,
        **cost,
    }

    if outcome.selected_generation is None or outcome.selected_pred is None:
        # 未修好：回退到澄清采用的轮，终态字段不动，只补轨迹与成本
        return replace(
            item,
            attempts=attempts,
            tokens=cost["tokens"]["total"],
            latency_s=cost["latency_s"]["total"],
            repair=repair_meta,
        )

    selected = outcome.selected_generation
    selected_pred = outcome.selected_pred
    return replace(
        item,
        predicted_sql=selected.sql,
        execution_ok=True,
        ex=outcome.selected_ex,
        error_code=None,
        error_message=None,
        latency_s=cost["latency_s"]["total"],
        raw_output=selected.raw,
        raw_truncated=len(selected.raw) > MAX_RAW_CHARS,
        result_hash=result_hash(selected_pred.columns, selected_pred.rows),
        result_row_count=selected_pred.row_count,
        result_truncated=selected_pred.truncated,
        failure_type=None if outcome.selected_ex else "semantic",
        attribution=outcome.selected_attribution,
        tokens=cost["tokens"]["total"],
        final_turn=outcome.selected_index,
        attempts=attempts,
        repair=repair_meta,
    )


def evaluate_one(
    sample: EvalSample,
    gold_cache: dict[str, SandboxResult],
    model: Any | None = None,
    *,
    business_semantics: bool = False,
    repair: bool = False,
    max_repairs: int = MAX_REPAIRS,
    knowledge_lookup: KnowledgeLookup | None = None,
) -> EvalItem:
    question = sample.question
    gold_sql = sample.gold_sql

    if gold_sql not in gold_cache:
        gold_cache[gold_sql] = execute_sql(gold_sql)
    gold = gold_cache[gold_sql]

    common: dict[str, Any] = {
        "id": sample.id,
        "question": question,
        "gold_sql": gold_sql,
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

    attribution: Attribution | None = None
    failure_type: str | None = None

    identity = sample.customer_unique_id if sample.scope == "customer" else None
    knowledge = knowledge_lookup(question) if knowledge_lookup is not None else None
    knowledge_kwargs: dict[str, Any] = {"knowledge": knowledge} if knowledge is not None else {}
    runtime = run_turn(
        lambda: generate_sql(
            question, model, customer_unique_id=identity,
            business_semantics=business_semantics,
            **knowledge_kwargs,
        ),
        execute=execute_sql,
    )
    generation = runtime.generation
    if generation is None:
        latency = runtime.latency_s
        label = runtime.error_code or "llm_error"
        attribution = Attribution(
            label=label,
            failure_type="generation",
            source="llm",
            detail=runtime.error_message or "",
        )
        attempt = build_attempt(
            1,
            "",
            "",
            None,
            False,
            latency,
            error_code=label,
            error_message=runtime.error_message,
            attribution=attribution,
            knowledge=knowledge.trace() if knowledge is not None else None,
        )
        return EvalItem(
            **common,
            error_code=label,
            error_message=runtime.error_message,
            latency_s=latency,
            failure_type="generation",
            attribution=attribution,
            attempts=[attempt],
            repair=_not_triggered_repair_meta([attempt]) if repair else None,
        )

    pred = runtime.execution
    assert pred is not None

    if not pred.ok:
        attribution = Attribution(
            label=pred.error_code or "execution_error",
            failure_type="execution",
            source="sandbox",
            detail=pred.error_message or "",
        )
        first_attempt = build_attempt(
            1,
            generation.sql,
            generation.raw,
            pred,
            False,
            generation.latency_s,
            tokens=generation.tokens,
            attribution=attribution,
            knowledge=generation.knowledge,
        )
        if repair:
            outcome = _run_repair_loop(
                sample,
                model,
                identity,
                business_semantics,
                gold,
                gold_cache,
                failed_sql=generation.sql,
                error_code=pred.error_code,
                error_message=pred.error_message,
                max_repairs=max_repairs,
                knowledge=knowledge,
                knowledge_already_recorded=knowledge is not None,
            )
            attempts = [first_attempt, *outcome.attempts]
            repair_cost = _repair_cost_block(attempts)
            repair_meta = _build_repair_meta(
                attempts,
                triggered=True,
                repair_count=outcome.repair_count,
                stop_reason=outcome.stop_reason,
                initial_error_code=pred.error_code,
                recovered=outcome.selected_pred is not None and outcome.selected_pred.ok,
                ex_repaired=outcome.selected_ex,
            )
            if outcome.selected_generation is not None and outcome.selected_pred is not None:
                selected = outcome.selected_generation
                selected_pred = outcome.selected_pred
                return EvalItem(
                    **common,
                    predicted_sql=selected.sql,
                    execution_ok=True,
                    ex=outcome.selected_ex,
                    error_code=None,
                    error_message=None,
                    latency_s=repair_cost["latency_s"]["total"],
                    raw_output=selected.raw,
                    raw_truncated=len(selected.raw) > MAX_RAW_CHARS,
                    result_hash=result_hash(selected_pred.columns, selected_pred.rows),
                    result_row_count=selected_pred.row_count,
                    result_truncated=selected_pred.truncated,
                    failure_type=None if outcome.selected_ex else "semantic",
                    attribution=outcome.selected_attribution,
                    tokens=repair_cost["tokens"]["total"],
                    final_turn=outcome.selected_index,
                    attempts=attempts,
                    repair=repair_meta,
                )
            return EvalItem(
                **common,
                predicted_sql=generation.sql,
                execution_ok=False,
                error_code=pred.error_code,
                error_message=pred.error_message,
                latency_s=repair_cost["latency_s"]["total"],
                raw_output=generation.raw,
                raw_truncated=len(generation.raw) > MAX_RAW_CHARS,
                result_truncated=pred.truncated,
                failure_type="execution",
                attribution=attribution,
                tokens=repair_cost["tokens"]["total"],
                final_turn=1,
                attempts=attempts,
                repair=repair_meta,
            )
        return EvalItem(
            **common,
            predicted_sql=generation.sql,
            execution_ok=False,
            error_code=pred.error_code,
            error_message=pred.error_message,
            latency_s=generation.latency_s,
            raw_output=generation.raw,
            raw_truncated=len(generation.raw) > MAX_RAW_CHARS,
            result_truncated=pred.truncated,
            failure_type="execution",
            attribution=attribution,
            tokens=generation.tokens,
            attempts=[first_attempt],
        )

    if not gold.ok:
        label = f"gold_error: {gold.error_code}"
        attribution = Attribution(
            label=label,
            failure_type="gold",
            source="sandbox",
            detail=gold.error_message or "",
        )
        attempt = build_attempt(
            1,
            generation.sql,
            generation.raw,
            pred,
            False,
            generation.latency_s,
            error_code=label,
            error_message=gold.error_message,
            tokens=generation.tokens,
            attribution=attribution,
            knowledge=generation.knowledge,
        )
        return EvalItem(
            **common,
            predicted_sql=generation.sql,
            execution_ok=True,
            error_code=label,
            error_message=gold.error_message,
            latency_s=generation.latency_s,
            raw_output=generation.raw,
            raw_truncated=len(generation.raw) > MAX_RAW_CHARS,
            result_hash=result_hash(pred.columns, pred.rows),
            result_row_count=pred.row_count,
            result_truncated=pred.truncated,
            failure_type="gold",
            attribution=attribution,
            tokens=generation.tokens,
            attempts=[attempt],
            repair=_not_triggered_repair_meta([attempt]) if repair else None,
        )

    comparison = compare_result_sets(gold.columns, gold.rows, pred.columns, pred.rows)

    if not comparison.equal:
        failure_type = "semantic"
        attribution = attribute_semantic(
            sample,
            generation.sql,
            pred_result=pred,
            compare_reason=comparison.reason,
            execute=lambda sql: _cached_execute(gold_cache, sql),
        )

    attempt = build_attempt(
        1,
        generation.sql,
        generation.raw,
        pred,
        comparison.equal,
        generation.latency_s,
        tokens=generation.tokens,
        attribution=attribution,
        knowledge=generation.knowledge,
    )
    return EvalItem(
        **common,
        predicted_sql=generation.sql,
        execution_ok=True,
        ex=comparison.equal,
        latency_s=generation.latency_s,
        raw_output=generation.raw,
        raw_truncated=len(generation.raw) > MAX_RAW_CHARS,
        result_hash=result_hash(pred.columns, pred.rows),
        result_row_count=pred.row_count,
        result_truncated=pred.truncated,
        failure_type=failure_type,
        attribution=attribution,
        tokens=generation.tokens,
        attempts=[attempt],
        repair=_not_triggered_repair_meta([attempt]) if repair else None,
    )
