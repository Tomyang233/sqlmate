"""批量评测调度：样本选择、模型创建、逐题分发、落盘与续跑。"""
from __future__ import annotations

from pathlib import Path
from time import perf_counter
from typing import Any, Callable

from sqlmate.agent.knowledge_context import KnowledgeLookup
from sqlmate.agent.knowledge_retrieval import RetrievalConfig
from sqlmate.agent.repair.protocol import MAX_REPAIRS
from sqlmate.agent.planning.loop import PlanningLimits, planning_runtime_config
from sqlmate.agent.planning.tools import TOOL_CONTRACT_VERSION
from sqlmate.agent.planning.trace import TRACE_VERSION
from ..execution.sandbox import SandboxResult
from ..llm import create_chat_model
from ..observability.model_http import model_http_case
from ..settings import get_settings
from .artifacts import RunRecorder
from .clarify import clarify_eval
from .dataset.dataset import SPLITS, load_samples
from .dataset.sampling import FAST_SLICE_SEED, select_fast_slice
from .records import apply_clarify_meta, to_record, item_from_record
from .results import EvalItem
from .single_case import evaluate_one, repair_after_clarify
from .summary import summarize

# 保留已有公共导入；实现与内部调用方均归属各职责模块。
from .records import build_attempt as build_attempt


class TokenBudgetExceeded(RuntimeError):
    """累计 token 超过运行预算；主动中止，避免单次实验成本失控。"""

    def __init__(self, spent: int, budget: int) -> None:
        self.spent = spent
        self.budget = budget
        super().__init__(f"token 预算超限：已用 {spent} > 上限 {budget}")


def _item_total_tokens(item: EvalItem) -> int:
    total = int((item.tokens or {}).get("total_tokens") or 0)
    detection = item.clarify_detection or {}
    total += int((detection.get("tokens") or {}).get("total_tokens") or 0)
    return total


def _records_total_tokens(records: list[dict[str, Any]]) -> int:
    """续跑时从已落盘记录恢复累计成本（attempts + 检测调用）。"""
    total = 0
    for record in records:
        for attempt in record.get("attempts") or []:
            total += int((attempt.get("tokens") or {}).get("total_tokens") or 0)
        detection = (record.get("clarify") or {}).get("detection") or {}
        total += int((detection.get("tokens") or {}).get("total_tokens") or 0)
    return total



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
    repair: bool = False,  # M3 自修复；默认关闭保持单轮行为
    max_repairs: int = MAX_REPAIRS,
    max_total_tokens: int | None = None,  # 运行级成本上限；超限记录当前题后中止
    on_run_created: Callable[[Path], None] | None = None,
    rag_pair: dict[str, Any] | None = None,
    planning: bool = False,
    planning_pair_id: str | None = None,
    expected_planning_runtime: dict[str, Any] | None = None,
    sample_ids: list[str] | None = None,
) -> list[EvalItem]:
    # G5 已通过：M2+M3 组合不再拒绝，改为在澄清终态后追加有界修复（见 single_case.repair_after_clarify）。
    if planning and (not clarify or stage == "v2-rag" or split == "test"):
        raise ValueError("规划评测需要澄清入口，且不与 RAG 或封存集同跑")
    settings = get_settings()
    planning_limits = PlanningLimits.from_settings(settings) if planning else None
    if planning_limits is not None and repair:
        planning_limits = PlanningLimits.model_validate({**planning_limits.model_dump(), "max_revisions": max_repairs})
    planning_meta: dict[str, Any] | None = (
        {"enabled": True, "tool_contract_version": TOOL_CONTRACT_VERSION,
         "trace_version": TRACE_VERSION, "budget": planning_limits.model_dump()}
        if planning_limits is not None else None
    )
    runtime_config = planning_runtime_config(settings) if planning_meta is not None else None
    if expected_planning_runtime is not None and runtime_config != expected_planning_runtime:
        raise ValueError("Planning 提示词或运行配置与冻结计划不一致")
    if planning_meta is not None:
        planning_meta["runtime"] = runtime_config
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
    if sample_ids is not None:
        if fast is not None or limit is not None:
            raise ValueError("固定样本 ID 不可与 fast 或 limit 同时使用")
        by_id = {sample.id: sample for sample in samples}
        if not sample_ids or len(set(sample_ids)) != len(sample_ids) or not set(sample_ids) <= by_id.keys():
            raise ValueError("固定样本 ID 为空、重复或超出当前数据切分")
        samples = [by_id[key] for key in sample_ids]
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

    knowledge_lookup = None
    knowledge_meta = None
    if stage == "v2-rag":
        if run_split == "test":
            raise ValueError("v2-rag 不使用封存的 test")
        if rag_pair is not None:
            config = RetrievalConfig(**rag_pair["knowledge"]["retrieval"])
            knowledge_lookup = KnowledgeLookup(settings, config)
        else:
            knowledge_lookup = KnowledgeLookup(settings)
        knowledge_meta = knowledge_lookup.pin_run()
        if rag_pair is not None and knowledge_meta != rag_pair["knowledge"]:
            raise ValueError("活动 RAG 配置与已冻结的配对计划不一致")
    knowledge_kwargs: dict[str, Any] = (
        {"knowledge_lookup": knowledge_lookup} if knowledge_lookup is not None else {}
    )
    planning_limits_kwargs: dict[str, Any] = (
        {"planning_limits": planning_limits} if planning_limits is not None else {}
    )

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
            repair=repair,
            max_repairs=max_repairs,
            settings=settings,
            **({"planning": planning_meta} if planning_meta is not None else {}),
            **({"planning_pair_id": planning_pair_id} if planning_pair_id is not None else {}),
            **({"knowledge": knowledge_meta} if knowledge_meta is not None else {}),
            **({"rag_pair_id": rag_pair["id"]} if rag_pair is not None else {}),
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

    # 续跑必须继承已花费的 token，否则预算下限会被重置
    spent_tokens = _records_total_tokens(recorder.records) if recorder is not None else 0

    pending = [sample for sample in samples if sample.id not in completed_ids]

    gold_cache: dict[str, SandboxResult] = {}
    results: list[EvalItem] = []

    try:
        model = None if planning else create_chat_model(
            streaming=False,
            enable_thinking=settings.llm_enable_thinking,
        )
        # 澄清检测用 fast 角色模型（未配置时回退主模型），仅 clarify=True 时创建
        fast_model = None
        if clarify:
            fast_model = create_chat_model(
                role="fast",
                streaming=False,
                enable_thinking=False,
            )

        for offset, sample in enumerate(pending, start=1):
            index = completed_count + offset
            started = perf_counter() if rag_pair is not None or planning_pair_id is not None else None
            with model_http_case(stage, sample.id):
                if clarify:
                    result, clarify_result, simulator = clarify_eval.evaluate_one_clarified(
                        sample,
                        gold_cache,
                        sql_model=model,
                        fast_model=fast_model,
                        business_semantics=business_semantics,
                        max_turns=max_turns,
                        **planning_limits_kwargs,
                        **knowledge_kwargs,
                    )
                    # 轨迹字段写回 EvalItem：summarize / 落盘 / 续跑同源，避免两份事实
                    apply_clarify_meta(
                        result, clarify_eval.clarify_block_meta(clarify_result, simulator)
                    )
                    if repair and not planning:
                        # M2+M3 组合：在澄清终态之后追加 M3 有界修复（只在终态执行失败时触发）。
                        # 修复轮接在澄清 attempts 之后，final_turn 指向实际采用轮，两者互不覆盖。
                        result = repair_after_clarify(
                            result,
                            sample,
                            gold_cache,
                            gold_cache,
                            model,
                            customer_unique_id=(
                                sample.customer_unique_id if sample.scope == "customer" else None
                            ),
                            business_semantics=business_semantics,
                            max_repairs=max_repairs,
                            **knowledge_kwargs,
                        )
                else:
                    result = evaluate_one(
                        sample,
                        gold_cache,
                        model,
                        business_semantics=business_semantics,
                        repair=repair,
                        max_repairs=max_repairs,
                        **knowledge_kwargs,
                    )
            results.append(result)
            if recorder is not None:
                record = to_record(index, sample, result)
                if started is not None:
                    record["pair_wall_s"] = round(perf_counter() - started, 6)
                recorder.record_item(record)
            mark = "PASS" if result.ex else "FAIL"
            print(
                f"[{index}/{len(samples)}] {result.id} {mark} "
                f"({result.latency_s:.2f}s, {result.error_code or 'ok'})"
            )
            if max_total_tokens is not None:
                spent_tokens += _item_total_tokens(result)
                if spent_tokens > max_total_tokens:
                    raise TokenBudgetExceeded(spent_tokens, max_total_tokens)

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
