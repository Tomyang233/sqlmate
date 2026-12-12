"""单轮单题评测：生成、沙箱执行、EX 裁决与语义归因。"""
from __future__ import annotations

import time
from typing import Any

from ..agent.generate import generate_sql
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


def evaluate_one(
    sample: EvalSample,
    gold_cache: dict[str, SandboxResult],
    model: Any | None = None,
    *,
    business_semantics: bool = False,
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

    started = time.perf_counter()
    try:
        identity = sample.customer_unique_id if sample.scope == "customer" else None
        generation = generate_sql(
            question,
            model,
            customer_unique_id=identity,
            business_semantics=business_semantics,
        )
    except Exception as exc:
        latency = time.perf_counter() - started
        label = f"llm_error: {type(exc).__name__}"
        attribution = Attribution(
            label=label,
            failure_type="generation",
            source="llm",
            detail=str(exc),
        )
        attempt = build_attempt(
            1,
            "",
            "",
            None,
            False,
            latency,
            error_code=label,
            error_message=str(exc),
            attribution=attribution,
        )
        return EvalItem(
            **common,
            error_code=label,
            error_message=str(exc),
            latency_s=latency,
            failure_type="generation",
            attribution=attribution,
            attempts=[attempt],
        )

    pred = execute_sql(generation.sql)

    if not pred.ok:
        attribution = Attribution(
            label=pred.error_code or "execution_error",
            failure_type="execution",
            source="sandbox",
            detail=pred.error_message or "",
        )
        attempt = build_attempt(
            1,
            generation.sql,
            generation.raw,
            pred,
            False,
            generation.latency_s,
            tokens=generation.tokens,
            attribution=attribution,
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
            attempts=[attempt],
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
    )
