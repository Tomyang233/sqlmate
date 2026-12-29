"""Freeze, run and report the v2.1 RAG experiment on the complete dev set."""

from __future__ import annotations

import argparse
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.calibrate_rag_threshold import calibrate
from scripts.compare_runs import validate_comparable, bootstrap_ex_diff, paired_counts
from sqlmate.agent.knowledge_context import KnowledgeLookup
from sqlmate.agent.knowledge_retrieval import RetrievalConfig
from sqlmate.evaluation.artifacts import build_meta, sha256_file
from sqlmate.evaluation.dataset.dataset import load_samples
from sqlmate.evaluation.runner import evaluate_file
from sqlmate.settings import PROJECT_ROOT, SKIP_DOTENV_ENV, Settings, load_env_files

DATASET = PROJECT_ROOT / "data/eval/dev.json"
SNAPSHOT = PROJECT_ROOT / "data/knowledge/olist-2026-12-20.1.json"
REFERENCE = PROJECT_ROOT / "artifacts/runs/20261213T210107_m2m3_dev140_deepseek-v4-flash-0731-w8a8_6873fa/run.json"
RUN_OPTIONS: dict[str, Any] = {
    "business_semantics": True, "clarify": True, "repair": True, "max_turns": 2, "max_repairs": 2,
}
STAGES = ("m2m3", "v2-rag")
N_DEV = 140
V1_DEV_SHA256 = "b550cb086ed4547db5579d9244a58994799b32065f2661138c7c592e2e3fc4cc"
METADATA_KEYS = ("model", "database", "clarify", "repair", "code")
# 传输层重试只影响网关失败后的重发次数，不改变模型生成配置；允许与 v1 参考不同，但必须写进计划与报告。
TRANSPORT_KEYS = ("max_retries",)
SEMANTIC_LABELS = frozenset({
    "ambiguous_intent", "wrong_join_path", "wrong_time_basis", "wrong_aggregation_grain", "wrong_filter",
})


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def freeze(settings: Settings, retrieval: RetrievalConfig = RetrievalConfig()) -> dict[str, Any]:
    if not settings.llm_api_key.get_secret_value():
        raise ValueError("请通过进程环境注入评测模型配置")
    if sha256_file(DATASET) != V1_DEV_SHA256:
        raise ValueError("dev 文件与 v1.0-final 的冻结 dev 快照不一致")
    samples = load_samples(DATASET)
    if len(samples) != N_DEV or any(sample.split != "dev" for sample in samples):
        raise ValueError("配对计划只能使用完整 dev 140")
    reference = read_json(REFERENCE)
    common = build_meta(
        "preview", DATASET, N_DEV, STAGES[0], "dev", None, settings=settings, **RUN_OPTIONS
    )
    for key in ("clarify", "repair"):
        if common[key] != reference[key]:
            raise ValueError(f"{key} 与 v1 最终 M2+M3 配置不一致")
    for key, value in common["model"].items():
        if key not in TRANSPORT_KEYS and value != reference["model"].get(key):
            raise ValueError(f"model.{key} 与 v1 最终 M2+M3 配置不一致")
    transport_override = {
        key: {"reference": reference["model"].get(key), "current": common["model"][key]}
        for key in TRANSPORT_KEYS
        if common["model"].get(key) != reference["model"].get(key)
    }
    for key in ("business_semantics_hash", "schema_hash", "system_prompt_hash"):
        if common["code"][key] != reference["code"][key]:
            raise ValueError(f"{key} 与 v1 最终配置不一致")
    manifest = common["database"]["manifest_sha256"]
    if not manifest or manifest != reference["database"]["manifest_sha256"]:
        raise ValueError("数据快照 manifest 与 v1 最终配置不一致")
    knowledge = KnowledgeLookup(settings, retrieval).pin_run()
    active = knowledge["active_build"]
    version = read_json(SNAPSHOT)["snapshot_version"]
    if not active or active["snapshot_sha256"] != sha256_file(SNAPSHOT) or active["snapshot_version"] != version:
        raise ValueError("未找到与冻结知识快照一致的活动索引")
    for key in ("embedding_model", "embedding_version", "embedding_dim", "distance_metric"):
        if not knowledge[key] or knowledge[key] != active[key]:
            raise ValueError(f"{key} 与活动索引不一致")
    if not settings.resolve_embedding_api_key().get_secret_value():
        raise ValueError("请通过进程环境注入 embedding 配置")
    return {
        "version": 1,
        "reference_run_id": reference["run_id"],
        "dataset": common["dataset"],
        "sample_ids": sorted(sample.id for sample in samples),
        "shared": {key: common[key] for key in METADATA_KEYS},
        "transport_override": {
            "differences": transport_override,
            "reason": "两臂共享同一重试策略；重试只影响网关失败后的重发次数，不改变模型生成配置",
        },
        "knowledge": knowledge,
        "budgets": {"token_growth": 0.20, "p95_wall_growth": 0.25},
        "semantic_labels": sorted(SEMANTIC_LABELS),
        "hypothesis": "RAG 减少首轮可归因的口径错误，终态 EX 不退",
        "rollback": "未达门时不启用 RAG，暂缓 v2.2",
    }


def load_arm(
    path: Path, plan: dict[str, Any], pair_id: str, stage: str,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    meta = read_json(path / "run.json")
    if meta.get("history") != "completed" or meta.get("stage") != stage or meta.get("rag_pair_id") != pair_id:
        raise ValueError(f"{stage} 未完成或不属于本配对计划")
    if meta["dataset"] != plan["dataset"] or any(meta[key] != plan["shared"][key] for key in METADATA_KEYS):
        raise ValueError(f"{stage} 的数据或共享配置与冻结计划不一致")
    if meta.get("knowledge") != (plan["knowledge"] if stage == STAGES[1] else None):
        raise ValueError(f"{stage} 的 RAG 配置与冻结计划不一致")

    items = {}
    for line in (path / "items.jsonl").read_text(encoding="utf-8").splitlines():
        item = json.loads(line)
        sample = item["sample"]
        sample_id = sample["id"]
        if sample["split"] != "dev" or sample_id in items or type(item["final"]["ex"]) is not bool:
            raise ValueError(f"{stage} 有重复、跨 split 或非法 EX 的记录")
        wall = item["pair_wall_s"]
        if not math.isfinite(wall) or wall <= 0:
            raise ValueError(f"{stage} 缺少有效墙钟耗时")
        items[sample_id] = item
    if sorted(items) != plan["sample_ids"]:
        raise ValueError(f"{stage} 的样本 ID 与冻结计划不一致")
    return meta, items


TRANSIENT_ERROR_MARKERS = (
    "OpenAIRateLimitError",
    "APIConnectionError",
    "APITimeoutError",
    "InternalServerError",
)


def _transient_failure(code: str | None) -> bool:
    text = code or ""
    return text.startswith("llm_error") or any(marker in text for marker in TRANSIENT_ERROR_MARKERS)


def llm_error_items(items: dict[str, dict[str, Any]]) -> list[str]:
    """任一轮次、终态或澄清检测出现网关瞬时错误的样本：先判定污染，再谈指标。"""
    bad: list[str] = []
    for key, item in items.items():
        codes = [attempt.get("error_code") for attempt in item["attempts"]]
        codes.append(item["final"].get("error_code"))
        detection = item.get("clarify", {}).get("detection") or {}
        codes.append(detection.get("reason"))
        if any(_transient_failure(code) for code in codes):
            bad.append(key)
    return sorted(bad)


def token_cost(item: dict[str, Any]) -> int | None:
    detection = item.get("clarify", {}).get("detection")
    if detection is None or (detection.get("reason") or "").startswith(
        ("classifier_error:", "classifier_retry_error:", "candidate_generation_failed:")
    ):
        return None
    calls = [attempt.get("tokens") for attempt in item["attempts"]]
    if detection.get("calls"):
        calls.append(detection.get("tokens"))
    if any(not isinstance(call, dict) or type(call.get("total_tokens")) is not int
           or call["total_tokens"] <= 0 for call in calls):
        return None
    total = sum(call["total_tokens"] for call in calls)
    for attempt in item["attempts"]:
        trace = attempt.get("knowledge")
        if not trace or trace.get("retrieval_reused"):
            continue
        embedding_tokens = trace.get("embedding_input_tokens")
        if type(embedding_tokens) is int and embedding_tokens > 0:
            total += embedding_tokens
        elif trace["status"] in {"hit", "miss"} or (trace.get("reason") or "").startswith("embedding"):
            return None
    return total


def inspect_trace(
    item: dict[str, Any], refs: set[str], build_id: int,
) -> tuple[str, list[str], int, int]:
    statuses = set()
    issues = []
    citations = option_sources = 0
    for attempt in item["attempts"]:
        trace = attempt.get("knowledge")
        if not trace or trace.get("status") not in {"hit", "miss", "fallback"}:
            issues.append("缺少有效检索记录")
            continue
        status = trace["status"]
        statuses.add(status)
        injected = set(trace["injected"])
        candidates = {entry["ref"] for entry in trace["candidates"]}
        if not injected <= refs & candidates or bool(injected) != (status == "hit"):
            issues.append("注入条目与冻结知识或候选集合不一致")
        if trace.get("reason") == "index_changed" or (
            status in {"hit", "miss"} and trace["build_id"] != build_id
        ):
            issues.append("逐题构建与冻结索引不一致")
        generation_refs = set(trace["citations"])
        citations += len(generation_refs)
        if not generation_refs <= injected:
            issues.append("生成引用不属于本轮注入")
        for sources in trace.get("option_citations", {}).values():
            source_refs = set(sources)
            option_sources += bool(source_refs)
            if not source_refs or not source_refs <= injected:
                issues.append("澄清选项缺少本轮注入依据")
    group = "fallback" if "fallback" in statuses else "hit" if "hit" in statuses else "miss" if statuses else "unknown"
    return group, issues, citations, option_sources


def total(tokens: list[int | None]) -> int | None:
    return None if None in tokens else sum(value for value in tokens if value is not None)


def percentile95(values: list[float]) -> float:
    return sorted(values)[math.ceil(len(values) * 0.95) - 1]


def display_pct(change: float | None) -> str:
    return "缺少有效观测" if change is None else f"{change:+.2%}"


def report(directory: Path) -> bool:
    freeze_path = directory / "pair-plan.json"
    plan = read_json(freeze_path)
    if len(plan["sample_ids"]) != N_DEV:
        raise ValueError("配对报告要求完整 dev 140")
    pair_id = sha256_file(freeze_path)
    base_meta, base = load_arm(directory / STAGES[0], plan, pair_id, STAGES[0])
    rag_meta, rag = load_arm(directory / STAGES[1], plan, pair_id, STAGES[1])
    validate_comparable(base_meta, rag_meta)
    active = plan["knowledge"]["active_build"]
    if sha256_file(SNAPSHOT) != active["snapshot_sha256"]:
        raise ValueError("报告引用校验所需的冻结知识快照不一致")
    refs = {f"{entry['id']}@{entry['version']}" for entry in read_json(SNAPSHOT)["entries"]}
    ids = plan["sample_ids"]
    base_bad = llm_error_items(base)
    rag_bad = llm_error_items(rag)
    contaminated = sorted(set(base_bad) | set(rag_bad))
    valid = not contaminated
    clean_ids = [key for key in ids if key not in contaminated]
    if not valid:
        (directory / "invalid-run.json").write_text(
            json.dumps(
                {
                    "reason": "网关限流或调用失败污染，运行判为无效",
                    "baseline_llm_error_items": len(base_bad),
                    "rag_llm_error_items": len(rag_bad),
                    "sample_ids": contaminated,
                },
                indent=2, ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    base_ex = {key: base[key]["final"]["ex"] for key in ids}
    rag_ex = {key: rag[key]["final"]["ex"] for key in ids}
    labels = set(plan["semantic_labels"])
    groups: dict[str, list[str]] = {name: [] for name in ("hit", "miss", "fallback", "unknown")}
    rows = []
    issues = []
    model_refs = option_refs = 0
    base_costs, rag_costs = [], []
    for key in ids:
        if not base[key]["gold"]["result_hash"] or base[key]["gold"] != rag[key]["gold"]:
            raise ValueError(f"{key} 的 gold 结果或查询不一致，不能配对")
        group, invalid, cited, sourced_options = inspect_trace(rag[key], refs, active["id"])
        groups[group].append(key)
        issues.extend(f"{key} {issue}" for issue in invalid)
        model_refs += cited
        option_refs += sourced_options
        baseline_tokens, candidate_tokens = token_cost(base[key]), token_cost(rag[key])
        base_costs.append(baseline_tokens)
        rag_costs.append(candidate_tokens)
        reasons = sorted({
            attempt["knowledge"]["reason"] for attempt in rag[key]["attempts"]
            if attempt.get("knowledge") and attempt["knowledge"].get("reason")
        })
        rows.append(
            f"| {key} | {group} | {int(base_ex[key])} → {int(rag_ex[key])} | "
            f"{base[key]['attribution'].get('label') or '—'} → {rag[key]['attribution'].get('label') or '—'} | "
            f"{baseline_tokens} → {candidate_tokens} | {base[key]['pair_wall_s']:.3f} → "
            f"{rag[key]['pair_wall_s']:.3f} | {', '.join(reasons) or '—'} |"
        )

    base_semantics = sum(item["attribution"].get("label") in labels for item in base.values())
    rag_semantics = sum(item["attribution"].get("label") in labels for item in rag.values())
    counts = paired_counts(ids, base_ex, rag_ex)
    ci = bootstrap_ex_diff(ids, base_ex, rag_ex)
    base_tokens, rag_tokens = total(base_costs), total(rag_costs)
    token_growth = rag_tokens / base_tokens - 1 if base_tokens and rag_tokens is not None else None
    base_p95 = percentile95([item["pair_wall_s"] for item in base.values()])
    rag_p95 = percentile95([item["pair_wall_s"] for item in rag.values()])
    wall_growth = rag_p95 / base_p95 - 1
    clean_counts = paired_counts(clean_ids, base_ex, rag_ex) if clean_ids else None
    clean_ci = bootstrap_ex_diff(clean_ids, base_ex, rag_ex) if clean_ids else None
    clean_base_tokens = total([token_cost(base[key]) for key in clean_ids])
    clean_rag_tokens = total([token_cost(rag[key]) for key in clean_ids])
    clean_growth = (
        clean_rag_tokens / clean_base_tokens - 1
        if clean_base_tokens and clean_rag_tokens is not None
        else None
    )
    budgets = plan["budgets"]
    gates = {
        "总体 EX 不退": counts["net"] >= 0,
        "首轮口径类错误净减少": rag_semantics < base_semantics,
        "引用可追溯且有生成引用证据": not issues and model_refs > 0,
        "token 增量在预算内": token_growth is not None and token_growth <= budgets["token_growth"],
        "P95 墙钟延迟在预算内": wall_growth <= budgets["p95_wall_growth"],
    }
    passed = valid and all(gates.values())
    validity = (
        "有效（0 条 llm_error）"
        if valid
        else f"无效，{len(contaminated)}/{len(ids)} 条出现 llm_error（v1 {len(base_bad)}、RAG {len(rag_bad)}）"
    )
    transport_diffs = (plan.get("transport_override") or {}).get("differences")
    if transport_diffs is None:
        # 旧计划没有豁免声明时直接与 v1 参考比对，避免报告把 3 → 6 误标为「一致」
        reference_model = read_json(REFERENCE)["model"]
        transport_diffs = {
            key: {"reference": reference_model.get(key), "current": base_meta["model"].get(key)}
            for key in TRANSPORT_KEYS
            if reference_model.get(key) != base_meta["model"].get(key)
        }
    transport_text = "；".join(
        f"{key} {item['reference']} → {item['current']}"
        for key, item in sorted(transport_diffs.items())
    ) or "与 v1 参考一致"
    lines = [
        "# v2.1.5 配对评测", "",
        f"- 配对计划 SHA-256 `{pair_id}`",
        f"- 运行有效性：{validity}",
        f"- 传输层重试策略与 v1 参考的差异：{transport_text}（只影响网关失败后的重发次数，不改变模型生成配置）",
        f"- 终态 EX 净变化 {counts['net']:+d} 题，成对 bootstrap 95% CI [{ci[0] * 100:+.2f}, {ci[1] * 100:+.2f}] pp",
        f"- 首轮口径类错误 {base_semantics} → {rag_semantics}",
        f"- 总 token {base_tokens} → {rag_tokens}，增量 {display_pct(token_growth)}，上限 {budgets['token_growth']:.0%}",
        f"- P95 单题墙钟延迟 {base_p95:.3f}s → {rag_p95:.3f}s，增量 {display_pct(wall_growth)}，上限 {budgets['p95_wall_growth']:.0%}",
        f"- 已记录生成引用 {model_refs} 条、有来源的澄清选项 {option_refs} 个、引用或轨迹问题 {len(issues)} 项",
        "", "## 验收门", "",
    ]
    if valid:
        lines += [
            *[f"- [{'x' if ok else ' '}] {name}" for name, ok in gates.items()],
            "", "结论通过。" if passed else "结论未通过。保留 v1 路径，暂缓 v2.2。",
        ]
    else:
        lines += [
            "本轮无效，五项验收门均不判定；不得据此回滚或推进 v2.2。",
            "结论无效：网关限流污染，需在配额恢复后使用新目录重跑。",
            "", "## 干净子集诊断（仅诊断，不用于验收）", "",
        ]
        if clean_counts is None:
            lines.append("无干净样本可配对。")
        else:
            lines += [
                f"- 样本数 {clean_counts['total']}，v1 EX "
                f"{(clean_counts['both_pass'] + clean_counts['regressed']) / clean_counts['total']:.2%}，"
                f"RAG EX {(clean_counts['both_pass'] + clean_counts['fixed']) / clean_counts['total']:.2%}，"
                f"净变化 {clean_counts['fixed'] - clean_counts['regressed']:+d} 题",
                f"- 成对 bootstrap 95% CI [{clean_ci[0] * 100:+.2f}, {clean_ci[1] * 100:+.2f}] pp"
                if clean_ci is not None else "- 样本不足，未计算区间",
                f"- 总 token {clean_base_tokens} → {clean_rag_tokens}，增量 {display_pct(clean_growth)}",
            ]
    lines += [
        "", "## 分层结果", "",
        "| 分层 | n | v1 EX | RAG EX | 错→对 | 对→错 | 仍对 | 仍错 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for group, members in {"总体": ids, **groups}.items():
        c = paired_counts(members, base_ex, rag_ex)
        rates = [
            f"{(c['both_pass'] + c[key]) / c['total']:.2%}" if c["total"] else "—"
            for key in ("regressed", "fixed")
        ]
        lines.append(
            f"| {group} | {c['total']} | {rates[0]} | {rates[1]} | {c['fixed']} | "
            f"{c['regressed']} | {c['both_pass']} | {c['both_fail']} |"
        )
    lines.extend(["", "## 首轮口径类归因", "", "| 归因 | v1 | RAG |", "| --- | ---: | ---: |"])
    for label in sorted(labels):
        before = sum(item["attribution"].get("label") == label for item in base.values())
        after = sum(item["attribution"].get("label") == label for item in rag.values())
        lines.append(f"| {label} | {before} | {after} |")
    lines.extend(["", "## 引用与轨迹问题", "", *([f"- {issue}" for issue in issues] or ["无。"]), ""])
    lines.extend([
        "## 逐题配对", "",
        "| ID | 检索分层 | 终态 EX | 首轮归因 | token | 墙钟秒 | 回退原因 |",
        "| --- | --- | --- | --- | --- | --- | --- |", *rows, "",
    ])
    calibration = plan.get("threshold_calibration")
    if calibration:
        probe_output = directory / "threshold-probes.json"
        if sha256_file(probe_output) != calibration["probe_result_sha256"]:
            raise ValueError("冻结的阈值探针结果已变化")
        if read_json(probe_output)["selected"] != plan["knowledge"]["retrieval"]["min_similarity"]:
            raise ValueError("配对阈值与冻结探针结果不一致")
        source = Path(calibration["original_pair"])
        original_plan_path = source / "pair-plan.json"
        original_id = sha256_file(original_plan_path)
        if original_id != calibration["original_pair_id"]:
            raise ValueError("原始配对计划已变化")
        original_plan = read_json(original_plan_path)
        _, original_base = load_arm(source / STAGES[0], original_plan, original_id, STAGES[0])
        _, original_rag = load_arm(source / STAGES[1], original_plan, original_id, STAGES[1])
        gains = [key for key in ids if not original_base[key]["final"]["ex"] and original_rag[key]["final"]["ex"]]
        lines.extend([
            "## 阈值实验与原始 RAG 收益", "",
            f"- 固定探针结果 SHA-256 `{calibration['probe_result_sha256']}`",
            f"- 相似度阈值 0.50 → {plan['knowledge']['retrieval']['min_similarity']:.2f}",
            f"- 原始转对 {len(gains)} 题，新 RAG 仍对 {sum(rag_ex[key] for key in gains)} 题。",
            "", "| ID | 新 v1 EX | 新 RAG EX |", "| --- | ---: | ---: |",
            *[f"| {key} | {int(base_ex[key])} | {int(rag_ex[key])} |" for key in gains], "",
        ])
    (directory / "rag-pair-report.md").write_text("\n".join(lines), encoding="utf-8")
    return passed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--report-only", action="store_true")
    parser.add_argument("--threshold-from", type=Path, help="使用独立探针校准阈值，指定原始有效配对目录")
    parser.add_argument(
        "--env-file",
        type=Path,
        action="append",
        metavar="PATH",
        help="可信本地运行器的配置文件，可重复；后指定的文件覆盖先前的，内容不回显",
    )
    args = parser.parse_args()
    directory = args.directory.resolve()
    try:
        env_files = list(args.env_file or [])
        if not args.report_only:
            missing = [str(path) for path in env_files if not path.is_file()]
            if missing:
                raise ValueError(f"配置文件不存在：{', '.join(missing)}")
            # 注入进程环境，让 evaluate_file 内部的 get_settings() 也看到同一份配置。
            load_env_files(env_files)
            os.environ[SKIP_DOTENV_ENV] = "1"
            settings = Settings(_env_file=env_files or None)
            plan_path = directory / "pair-plan.json"
            previous = read_json(plan_path) if plan_path.exists() else None
            source_path = args.threshold_from
            if source_path is None and previous and previous.get("threshold_calibration"):
                source_path = Path(previous["threshold_calibration"]["original_pair"])
            if source_path is not None:
                source = source_path.resolve()
                if source == directory:
                    raise ValueError("阈值实验需要新目录")
                original_path = source / "pair-plan.json"
                original = read_json(original_path)
                plan = freeze(settings, RetrievalConfig(**original["knowledge"]["retrieval"]))
                for key in ("dataset", "sample_ids", "shared", "knowledge", "budgets", "semantic_labels"):
                    if plan[key] != original[key]:
                        raise ValueError(f"原始配对的 {key} 不一致，无法只调整阈值")
                directory.mkdir(parents=True, exist_ok=True)
                probe_output = directory / "threshold-probes.json"
                evidence = calibrate(settings, plan["knowledge"], probe_output)
                if evidence["selected"] is None:
                    raise ValueError("没有更严格的阈值通过全部冻结探针，停止 dev 配对")
                plan["knowledge"]["retrieval"]["min_similarity"] = evidence["selected"]
                plan["threshold_calibration"] = {
                    "original_pair": str(source),
                    "original_pair_id": sha256_file(original_path),
                    "probe_result_sha256": sha256_file(probe_output),
                }
            else:
                retrieval = RetrievalConfig(**previous["knowledge"]["retrieval"]) if previous else RetrievalConfig()
                plan = freeze(settings, retrieval)
            directory.mkdir(parents=True, exist_ok=True)
            if previous is not None:
                # 旧计划可能尚未写入传输层豁免声明：只在缺该键时忽略，其余字段仍须逐项一致。
                missing_override = "transport_override" not in previous
                if any(
                    previous.get(key) != value
                    for key, value in plan.items()
                    if not (key == "transport_override" and missing_override)
                ):
                    raise ValueError("当前环境与已有配对计划不一致，请使用新目录")
            else:
                with plan_path.open("x", encoding="utf-8") as handle:
                    json.dump(
                        {**plan, "frozen_at": datetime.now(timezone.utc).isoformat()},
                        handle, indent=2, ensure_ascii=False,
                    )
            pair = {"id": sha256_file(plan_path), "knowledge": plan["knowledge"]}
            for stage in STAGES:
                arm = directory / stage
                stored = arm / "run.json"
                done = stored.exists() and read_json(stored).get("history") == "completed"
                items_path = arm / "items.jsonl"
                # 已完成但记录不全（如剔除污染记录后）仍需续跑补齐，否则样本 ID 校验必然失败
                recorded = len(items_path.read_text(encoding="utf-8").splitlines()) if items_path.exists() else 0
                if not done or recorded < len(plan["sample_ids"]):
                    evaluate_file(
                        DATASET, split="dev", stage=stage, save=True, run_dir=arm,
                        resume=stored.exists(), rag_pair=pair, **RUN_OPTIONS,
                    )
                _, items = load_arm(arm, plan, pair["id"], stage)
                bad = llm_error_items(items)
                if bad:
                    (directory / "invalid-run.json").write_text(
                        json.dumps(
                            {
                                "stage": stage,
                                "llm_error_items": len(bad),
                                "sample_ids": bad,
                                "reason": "网关限流或调用失败污染，运行判为无效",
                            },
                            indent=2, ensure_ascii=False,
                        ),
                        encoding="utf-8",
                    )
                    raise ValueError(
                        f"{stage} 出现 {len(bad)} 条 llm_error，运行判为无效；"
                        "请配额恢复后使用新目录重跑"
                    )
        passed = report(directory)
    except (KeyError, OSError, ValueError) as exc:
        parser.exit(1, f"配对评测未完成：{exc}\n")
    print(directory / "rag-pair-report.md")
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
