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
from .adjudication.attribution import UNKNOWN_LABEL, Attribution, attribute_semantic
from .adjudication.compare import compare_result_sets
from .adjudication.noise import noise_band_pp
from .artifacts import SCHEMA_VERSION, RunRecorder, result_hash
from .dataset.dataset import SPLITS, EvalSample, load_samples
from .dataset.sampling import FAST_SLICE_SEED, select_fast_slice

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
    ambiguity_slot: str | None = None  # 仅 ambiguous 样本有值，供按歧义类型切片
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
    # 终态取自第几次 attempt（1-based）；单轮恒为 1，澄清回退时也为 1。
    # 落盘进 clarify.final_turn，item_from_record 据此选 attempt，避免误取最后一轮。
    final_turn: int = 1
    attempts: list[dict[str, Any]] = field(default_factory=list)
    # M2 澄清轨迹摘录：summarize 与续跑共用 item 作为唯一内存事实。
    # 非澄清 run 全部为 None，落盘时 clarify 块只有 final_turn。
    clarify_detection: dict[str, Any] | None = None
    oracle_outcome: str | None = None
    asked_slot: str | None = None
    terminated_reason: str | None = None
    max_turns: int | None = None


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


def _apply_clarify_meta(item: EvalItem, meta: dict[str, Any]) -> None:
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
            "expected_error_hit": _expected_error_hit(item.error_code, expected_error),
        },
        # 多轮感知元数据：final_turn + （M2）检测 / oracle outcome / 终止原因。
        # 旧记录（M0/M1）无此键，item_from_record 缺省按 1 处理，保持兼容。
        "clarify": clarify_block,
        "attribution": first_attribution,
    }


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

    # 澄清 run 的 item.latency_s / tokens 是各轮之和（见 clarify_result_to_eval_item），
    # 续跑必须同样聚合，否则多轮记录的延迟与成本会比一次性运行少算。
    if max_turns is not None:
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
    fast: int | None = None,  # 两层评测：先在 N 条分层小切片上快跑判方向
    fast_seed: int = FAST_SLICE_SEED,
    clarify: bool = False,  # M2 澄清编排；默认关闭保持 M0/M1 单轮行为
    max_turns: int = 2,  # 澄清最大轮次（镜像 clarify_loop.MAX_TURNS），仅 clarify=True 生效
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
    if fast is not None:
        # 两层评测第一层：固定分层小切片，seed 固定可复现、可配对比较
        samples = select_fast_slice(samples, size=fast, seed=fast_seed)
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
            fast_size=fast,
            fast_seed=fast_seed,
            clarify=clarify,
            max_turns=max_turns,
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
        # 澄清检测用 fast 角色模型（未配置时回退主模型），仅 clarify=True 时创建
        fast_model = None
        clarify_eval_helpers: tuple[Any, Any] | None = None
        if clarify:
            fast_model = create_chat_model(
                role="fast",
                streaming=False,
                enable_thinking=False,
            )
            # 延迟导入：clarify_eval → runner，运行时导入打破循环
            from .clarify.clarify_eval import clarify_block_meta, evaluate_one_clarified

            clarify_eval_helpers = (evaluate_one_clarified, clarify_block_meta)

        for offset, sample in enumerate(pending, start=1):
            index = completed_count + offset
            if clarify_eval_helpers is not None:
                evaluate_one_clarified, clarify_block_meta = clarify_eval_helpers
                result, clarify_result, simulator = evaluate_one_clarified(
                    sample,
                    gold_cache,
                    sql_model=model,
                    fast_model=fast_model,
                    business_semantics=business_semantics,
                    max_turns=max_turns,
                )
                # 轨迹字段写回 EvalItem：summarize / 落盘 / 续跑同源，避免两份事实
                _apply_clarify_meta(result, clarify_block_meta(clarify_result, simulator))
            else:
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
        # 配对比较时的噪声带阈值（pp）；单 run 仅作参考，信号判定需 compare_runs
        "noise_band_pp": noise_band_pp(total),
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


def _group_by_ambiguity(results: list[EvalItem]) -> dict[str, dict[str, Any]]:
    """按歧义槽位切片；非 ambiguous 样本归入 n/a（阶段 4 之后的归因入口）。"""
    groups: dict[str, list[EvalItem]] = {}
    for result in results:
        key = result.ambiguity_slot or "n/a"
        groups.setdefault(key, []).append(result)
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


def _attempt_ex(attempt: dict[str, Any]) -> bool:
    return bool(attempt.get("ex"))


def _transition_stats(results: list[EvalItem]) -> dict[str, Any]:
    """首轮 EX 与终态 EX 的双向转移（澄清增益的逐题口径）。"""
    counts = {"both_pass": 0, "fixed": 0, "regressed": 0, "both_fail": 0}
    fixed_ids: list[str] = []
    regressed_ids: list[str] = []
    for result in results:
        first = _attempt_ex(result.attempts[0]) if result.attempts else result.ex
        final = result.ex
        if first and final:
            counts["both_pass"] += 1
        elif not first and final:
            counts["fixed"] += 1
            fixed_ids.append(result.id)
        elif first and not final:
            counts["regressed"] += 1
            regressed_ids.append(result.id)
        else:
            counts["both_fail"] += 1
    return {
        **counts,
        "net": counts["fixed"] - counts["regressed"],
        "fixed_ids": fixed_ids,
        "regressed_ids": regressed_ids,
    }


def _add_token_totals(
    target: dict[str, int], tokens: dict[str, Any] | None
) -> None:
    if not tokens:
        return
    for key in target:
        target[key] += int(tokens.get(key) or 0)


def _clarify_stats(results: list[EvalItem]) -> dict[str, Any]:
    """澄清专项统计：轮数、oracle 作答、终止原因、检测与成本拆分。

    仅统计带澄清轨迹的 item（``max_turns`` 非空）。非澄清 run 返回
    ``{"enabled": False}``，与旧 summary 的读取方完全兼容。
    """
    items = [result for result in results if result.max_turns is not None]
    if not items:
        return {"enabled": False}

    outcomes: dict[str, int] = {}
    reasons: dict[str, int] = {}
    detected = 0
    divergent = 0
    tokens = {
        "detection": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        "first_turn": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        "clarify_turns": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        "total": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
    }
    latency = {"detection": 0.0, "first_turn": 0.0, "clarify_turns": 0.0}
    turns = [len(result.attempts) for result in items]

    for result in items:
        if result.clarify_detection is not None:
            detected += 1
            if result.clarify_detection.get("divergent"):
                divergent += 1
            _add_token_totals(tokens["detection"], result.clarify_detection.get("tokens"))
            latency["detection"] += float(
                result.clarify_detection.get("latency_s") or 0.0
            )
        if result.attempts:
            _add_token_totals(tokens["first_turn"], result.attempts[0].get("tokens"))
            latency["first_turn"] += float(result.attempts[0].get("latency_s") or 0.0)
        for attempt in result.attempts[1:]:
            _add_token_totals(tokens["clarify_turns"], attempt.get("tokens"))
            latency["clarify_turns"] += float(attempt.get("latency_s") or 0.0)
        if result.oracle_outcome:
            outcomes[result.oracle_outcome] = outcomes.get(result.oracle_outcome, 0) + 1
        if result.terminated_reason:
            reasons[result.terminated_reason] = reasons.get(result.terminated_reason, 0) + 1

    for key in ("detection", "first_turn", "clarify_turns"):
        for token_key, value in tokens[key].items():
            tokens["total"][token_key] += value
    total_latency = sum(latency.values())

    asked_turns = [len(result.attempts) for result in items if len(result.attempts) > 1]
    return {
        "enabled": True,
        "items": len(items),
        "detected": detected,
        "divergent": divergent,
        "asked": sum(1 for result in items if result.asked_slot is not None),
        "avg_turns_all": round(sum(turns) / len(turns), 4),
        "avg_turns_asked": (
            round(sum(asked_turns) / len(asked_turns), 4) if asked_turns else 0.0
        ),
        "oracle_outcomes": dict(sorted(outcomes.items())),
        "terminated_reasons": dict(sorted(reasons.items())),
        # 降级即回退基线；单独提一个标量，避免读方记字符串
        "degraded": reasons.get("degraded", 0),
        "tokens": tokens,
        "latency_s": {
            **{key: round(value, 3) for key, value in latency.items()},
            "total": round(total_latency, 3),
        },
    }


def summarize(results: list[EvalItem]) -> dict[str, Any]:
    """汇总评测结果。

    失败分布（failure_types / attribution / semantic_*）固定取首轮 attempts[0]，
    避免自修复或后续重试成功后首轮错误从分布中消失；终态分布单独放在
    final_failure_types 中。

    同时输出 EX@first / EX@final、首轮→终态双向转移（transitions）与澄清专项
    统计（clarify：轮数、oracle outcome、终止原因、检测与成本拆分）。非澄清
    run 的 clarify 为 ``{"enabled": False}``，旧读取方无需改动。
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
    # EX@first：首轮基线（澄清 run 中即 turn 1）；单轮下与终态 EX 相同
    ex_first = sum(
        1
        for r in results
        if (_attempt_ex(r.attempts[0]) if r.attempts else r.ex)
    )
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
        # 主指标 EX@final（澄清后）与观测指标 EX@first（首轮基线）并列
        "ex_first": ex_first,
        "ex_first_rate": round(ex_first / total, 4),
        "ex_final": ex,
        "ex_final_rate": round(ex / total, 4),
        "transitions": _transition_stats(results),
        # 澄清专项统计；非澄清 run 为 {"enabled": False}，旧读取方无感
        "clarify": _clarify_stats(results),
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
        "by_ambiguity": _group_by_ambiguity(results),
    }
    return summary
