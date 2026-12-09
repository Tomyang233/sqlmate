"""评测循环：生成 SQL -> 沙箱执行 -> 与 gold 做 EX 比较。

每次运行默认落盘到 artifacts/runs/{run_id}/，见 evaluation/artifacts.py。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..agent.generate import generate_sql
from ..execution.sandbox import SandboxResult, execute_sql
from ..llm import create_chat_model
from ..settings import get_settings
from .artifacts import SCHEMA_VERSION, RunRecorder, result_hash
from .attribution import UNKNOWN_LABEL, Attribution, attribute_semantic
from .compare import compare_result_sets
from .dataset import SPLITS, EvalSample, load_samples

MAX_RAW_CHARS = 4000


@dataclass
class EvalItem:
    """单题评测结果。

    failure_type 表示终态失败类型；失败分布以 attempts[0] 为准，
    attribution 保留首轮归因，供落盘与兼容使用。
    """

    id: str
    question: str
    gold_sql: str
    category: str = ""
    difficulty: str | None = None
    split: str | None = None
    scope: str = "global"
    expected_error: str | None = None
    tables: tuple[str, ...] = ()
    operators: tuple[str, ...] = ()
    predicted_sql: str = ""
    execution_ok: bool = False
    ex: bool = False
    error_code: str | None = None
    error_message: str | None = None
    latency_s: float = 0.0
    raw_output: str = ""
    raw_truncated: bool = False
    result_hash: str = ""
    result_row_count: int = 0
    result_truncated: bool = False
    gold_result_hash: str = ""
    gold_row_count: int = 0
    gold_truncated: bool = False
    failure_type: str | None = None
    attribution: Attribution | None = None
    tokens: dict[str, int] | None = None
    attempts: list[dict[str, Any]] = field(default_factory=list)


def _build_attempt(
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
        "sql": sql,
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


def _first_attempt_attribution(item: EvalItem) -> dict[str, Any] | None:
    """首轮归因是语义分布的唯一来源，不依赖自修复后的终态。"""
    if not item.attempts:
        return item.attribution.to_dict() if item.attribution is not None else None
    attribution = item.attempts[0].get("attribution")
    return attribution if isinstance(attribution, dict) else None


def _first_attempt_failure_type(item: EvalItem) -> str | None:
    if not item.attempts:
        return item.failure_type
    attribution = item.attempts[0].get("attribution")
    if not isinstance(attribution, dict):
        return None
    failure_type = attribution.get("failure_type")
    return str(failure_type) if failure_type else None


def _first_attempt_label(item: EvalItem) -> str | None:
    attribution = _first_attempt_attribution(item)
    if attribution is None:
        return None
    label = attribution.get("label")
    return str(label) if label else None


def _expected_error_hit(
    error_code: str | None, expected_error: str | None
) -> bool | None:
    """实际错误码是否命中预期错误码；没有预期错误码时返回 None。"""
    if not expected_error:
        return None
    return error_code == expected_error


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
        attempt = _build_attempt(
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
        attempt = _build_attempt(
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
        attempt = _build_attempt(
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

    attempt = _build_attempt(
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


def _to_record(index: int, sample: EvalSample, item: EvalItem) -> dict[str, Any]:
    first_attempt = item.attempts[0] if item.attempts else None
    first_attribution = _first_attempt_attribution(item)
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
            "expected_error_hit": _expected_error_hit(item.error_code, expected_error),
        },
        "attribution": first_attribution,
    }


def item_from_record(record: dict[str, Any]) -> EvalItem:
    """从 items.jsonl 记录还原 EvalItem，供续跑后重算完整汇总。"""
    sample = record.get("sample") or {}
    gold = record.get("gold") or {}
    attempts = record.get("attempts") or []
    final = record.get("final") or {}
    first_attempt = attempts[0] if attempts else {}
    last_attempt = attempts[-1] if attempts else {}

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
        tables=tuple(sample.get("tables") or ()),
        operators=tuple(sample.get("operators") or ()),
        predicted_sql=str(final.get("sql") or ""),
        execution_ok=bool(last_attempt.get("execution_ok")),
        ex=bool(final.get("ex")),
        error_code=final.get("error_code"),
        latency_s=float(last_attempt.get("latency_s") or 0.0),
        tokens=first_attempt.get("tokens") or None,
        result_truncated=bool(last_attempt.get("truncated")),
        failure_type=final.get("failure_type"),
        attribution=attribution,
        attempts=list(attempts),
    )


def evaluate_file(
    path: str | Path,
    limit: int | None = None,
    *,
    split: str | None = None,  # dev=阶段基线；test 封存，只在最终版显式传
    stage: str = "diag",  # diag=诊断/冒烟；阶段基线需显式传 m0/m1/m2/m3
    save: bool | None = None,
    run_dir: str | Path | None = None,
    resume: bool = False,
    business_semantics: bool = False,  # A1 口径组开关；默认关闭以复现 M0 prompt
    on_run_created: Callable[[Path], None] | None = None,
) -> list[EvalItem]:
    settings = get_settings()
    if save is None:
        save = settings.save_artifacts
    if resume and (not save or run_dir is None):
        raise ValueError("续跑需要落盘并指定 --run-dir")

    samples = load_samples(path)
    if split is not None:
        if split not in SPLITS:
            raise ValueError(f"未知 split：{split!r}，只支持 {SPLITS}")
        samples = [sample for sample in samples if sample.split == split]
        if not samples:
            raise ValueError(f"{path} 中没有 split={split} 的样本")
    elif any(sample.split == "test" for sample in samples):
        raise ValueError(
            "数据集包含封存的 test 样本，必须显式指定 --split dev"
            "（最终评测才用 --split test）"
        )
    if limit is not None:
        samples = samples[:limit]

    if split is not None:
        run_split: str | None = split
    else:
        splits = sorted({sample.split for sample in samples if sample.split is not None})
        run_split = "/".join(splits) if splits else None

    recorder = None
    completed_ids: set[str] = set()
    completed_count = 0
    if save:
        recorder = RunRecorder.create(
            dataset_path=path,
            samples=samples,
            stage=stage,
            split=run_split,
            limit=limit,
            run_dir=run_dir,
            resume=resume,
            business_semantics=business_semantics,
            settings=settings,
        )
        if resume:
            completed_ids = {
                str(record["sample"]["id"])
                for record in recorder.records
                if isinstance(record.get("sample"), dict) and record["sample"].get("id")
            }
            completed_count = len(recorder.records)
        if on_run_created is not None:
            on_run_created(recorder.run_dir)

    pending = [sample for sample in samples if sample.id not in completed_ids]

    gold_cache: dict[str, SandboxResult] = {}
    results: list[EvalItem] = []

    try:
        model = create_chat_model(
            streaming=False,
            enable_thinking=settings.llm_enable_thinking,
        )
        for offset, sample in enumerate(pending, start=1):
            index = completed_count + offset
            result = evaluate_one(
                sample,
                gold_cache,
                model,
                business_semantics=business_semantics,
            )
            results.append(result)
            if recorder is not None:
                recorder.record_item(_to_record(index, sample, result))
            mark = "PASS" if result.ex else "FAIL"
            print(
                f"[{index}/{len(samples)}] {result.id} {mark} "
                f"({result.latency_s:.2f}s, {result.error_code or 'ok'})"
            )

        if recorder is not None and resume:
            # 续跑的汇总必须包含已落盘的历史记录，否则基线分母会少算
            summary = summarize(
                [item_from_record(record) for record in recorder.records]
            )
        else:
            summary = summarize(results)
        if recorder is not None:
            recorder.finish(summary)
    except Exception as exc:
        if recorder is not None:
            recorder.fail(exc)
        raise

    return results


def _rates(results: list[EvalItem]) -> dict[str, Any]:
    total = len(results)
    exec_ok = sum(1 for r in results if r.execution_ok)
    ex = sum(1 for r in results if r.ex)
    return {
        "total": total,
        "execution_ok": exec_ok,
        "execution_rate": round(exec_ok / total, 4) if total else 0.0,
        "ex": ex,
        "ex_rate": round(ex / total, 4) if total else 0.0,
    }


def _group_by(results: list[EvalItem], field: str) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[EvalItem]] = {}
    for result in results:
        key = getattr(result, field) or "unassigned"
        groups.setdefault(key, []).append(result)
    return {key: _rates(group) for key, group in sorted(groups.items())}


def _group_by_table_count(results: list[EvalItem]) -> dict[str, dict[str, Any]]:
    groups: dict[int, list[EvalItem]] = {}
    for result in results:
        groups.setdefault(len(result.tables), []).append(result)
    return {str(key): _rates(groups[key]) for key in sorted(groups)}


def _group_by_operator(results: list[EvalItem]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[EvalItem]] = {}
    for result in results:
        for operator in result.operators or ("untagged",):
            groups.setdefault(operator, []).append(result)
    return {key: _rates(group) for key, group in sorted(groups.items())}


def _attribution_by_category(results: list[EvalItem]) -> dict[str, dict[str, int]]:
    groups: dict[str, dict[str, int]] = {}
    for result in results:
        label = _first_attempt_label(result)
        if label is None:
            continue
        key = result.category or "unassigned"
        counts = groups.setdefault(key, {})
        counts[label] = counts.get(label, 0) + 1
    return {
        key: dict(sorted(counts.items())) for key, counts in sorted(groups.items())
    }


def _attribution_by_operator(results: list[EvalItem]) -> dict[str, dict[str, int]]:
    groups: dict[str, dict[str, int]] = {}
    for result in results:
        label = _first_attempt_label(result)
        if label is None:
            continue
        for operator in result.operators or ("untagged",):
            counts = groups.setdefault(operator, {})
            counts[label] = counts.get(label, 0) + 1
    return {
        key: dict(sorted(counts.items())) for key, counts in sorted(groups.items())
    }


def _expected_error_stats(results: list[EvalItem]) -> dict[str, Any]:
    total = 0
    matched = 0
    by_code: dict[str, dict[str, int]] = {}
    for result in results:
        if not result.expected_error:
            continue
        total += 1
        bucket = by_code.setdefault(result.expected_error, {"total": 0, "matched": 0})
        bucket["total"] += 1
        if _expected_error_hit(result.error_code, result.expected_error) is True:
            matched += 1
            bucket["matched"] += 1
    return {
        "total": total,
        "matched": matched,
        "missed": total - matched,
        "by_code": {code: by_code[code] for code in sorted(by_code)},
    }


def summarize(results: list[EvalItem]) -> dict[str, Any]:
    """汇总评测结果。

    失败分布（failure_types / attribution / semantic_*）固定取首轮 attempts[0]，
    避免自修复或后续重试成功后首轮错误从分布中消失；终态分布单独放在
    final_failure_types 中。
    """
    total = len(results)
    if total == 0:
        return {"total": 0}

    latencies = sorted(r.latency_s for r in results)
    p50_index = min(len(latencies) - 1, int(len(latencies) * 0.5))
    p95_index = min(len(latencies) - 1, int(len(latencies) * 0.95))

    attribution: dict[str, int] = {}
    failure_types: dict[str, int] = {}
    semantic_labels: dict[str, int] = {}
    final_failure_types: dict[str, int] = {}
    for result in results:
        if result.failure_type:
            final_failure_types[result.failure_type] = (
                final_failure_types.get(result.failure_type, 0) + 1
            )

        failure_type = _first_attempt_failure_type(result)
        if failure_type:
            failure_types[failure_type] = failure_types.get(failure_type, 0) + 1
        label = _first_attempt_label(result)
        if label:
            attribution[label] = attribution.get(label, 0) + 1
            if failure_type == "semantic":
                semantic_labels[label] = semantic_labels.get(label, 0) + 1

    semantic_failures = failure_types.get("semantic", 0)
    attributed_semantic = sum(
        count for label, count in semantic_labels.items() if label != UNKNOWN_LABEL
    )

    token_totals = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    token_items = 0
    for result in results:
        if not result.tokens:
            continue
        token_items += 1
        for key in token_totals:
            token_totals[key] += int(result.tokens.get(key) or 0)

    exec_ok = sum(1 for r in results if r.execution_ok)
    ex = sum(1 for r in results if r.ex)
    llm_errors = sum(
        1 for r in results if r.error_code and r.error_code.startswith("llm_error")
    )
    evaluated_total = total - llm_errors

    summary: dict[str, Any] = {
        "total": total,
        "execution_ok": exec_ok,
        "execution_rate": round(exec_ok / total, 4),
        "ex": ex,
        "ex_rate": round(ex / total, 4),
        # 参考值：LLM 调用失败不是模型能力问题，主指标分母仍固定为 total
        "ex_rate_excluding_llm_errors": (
            round(ex / evaluated_total, 4) if evaluated_total else 0.0
        ),
        "avg_latency_s": round(sum(latencies) / total, 3),
        "p50_latency_s": round(latencies[p50_index], 3),
        "p95_latency_s": round(latencies[p95_index], 3),
        "max_latency_s": round(latencies[-1], 3),
        "errors": {
            r.error_code: sum(1 for x in results if x.error_code == r.error_code)
            for r in results
            if r.error_code
        },
        "gold_errors": sum(
            1 for r in results if r.error_code and r.error_code.startswith("gold_error")
        ),
        "llm_errors": llm_errors,
        "result_truncated": sum(1 for r in results if r.result_truncated),
        "failure_types": failure_types,
        "final_failure_types": final_failure_types,
        "semantic_failures": semantic_failures,
        "attributed_semantic_failures": attributed_semantic,
        "unknown_semantic": semantic_labels.get(UNKNOWN_LABEL, 0),
        "semantic_errors": semantic_labels,
        # 预测命中 ambiguous 样本的另一条合法候选：只作观测，不改变 EX
        "ambiguous_intent_hits": attribution.get("ambiguous_intent", 0),
        "attribution": attribution,
        "attribution_by_category": _attribution_by_category(results),
        "attribution_by_operator": _attribution_by_operator(results),
        "expected_error": _expected_error_stats(results),
        "tokens": {**token_totals, "items": token_items},
        "by_category": _group_by(results, "category"),
        "by_difficulty": _group_by(results, "difficulty"),
        "by_split": _group_by(results, "split"),
        "by_scope": _group_by(results, "scope"),
        "by_table_count": _group_by_table_count(results),
        "by_operator": _group_by_operator(results),
    }
    return summary
