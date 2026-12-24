"""阶段 6.2 能力证据页：只读 ``artifacts/runs/`` 的证据聚合。

页面面向评估者：首屏边界声明 + 默认 3 块（我理解的问题 / 需要你确认 / 答案），
检测、生成、执行与判定细节降级到 4 个折叠组。所有数字都来自已落盘的
``run.json`` / ``summary.json`` / ``items.jsonl``，本模块不调用模型、不重跑沙箱，
也不读取 test 样本；演示样本只从 dev 里挑。

三条口径固定在这里，不交给前端自由拼装：

- 误追问率必须与样本条件一起出现（clear 全量、判定规则、检测空间、0/N 上界）；
- 配对比较先校验数据集与共享配置一致，再按题配对，只报翻转与净变化；
- n 不足时标 ``insufficient_sample``，不给百分比。
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

from sqlmate.agent.clarify.protocol import (
    CLARIFICATION_SLOTS,
    build_question,
    clarification_protocol_hash,
)
from sqlmate.settings import get_settings

from .presentation.explain import trace_sql

RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
DEMO_LIMIT = 3
SEMANTICS_LIMIT = 3
BOOTSTRAP_RESAMPLES = 1000
BOOTSTRAP_SEED = 42
INSUFFICIENT_THRESHOLD = 10
DEV_FULL_COUNT = 140

# 与 scripts/compare_runs.py 一致：这些配置必须相同才允许配对比较。
_PROTECTED_CODE_KEYS = ("system_prompt_hash", "schema_hash")
_PROTECTED_MODEL_KEYS = ("name", "temperature", "seed", "enable_thinking")

BOUNDARY_SUMMARY = (
    "test 封存，本页仅 dev 140 条；A2 未触发、A3 未启用；歧义仅覆盖 v1 六槽位；"
    "EX = 结果集一致 ≠ 业务正确；只读 artifacts/runs/，不调模型、不重跑沙箱。"
)

BOUNDARY_STATEMENTS: tuple[str, ...] = (
    "test 封存：本页只展示 dev（140 条）的落盘产物，test 67 条不参与任何展示。",
    "A2（schema 检索）未触发，A3（few-shot）未启用；折叠组里的表 / 列来自实际执行 SQL 的解析，不是召回结果。",
    "歧义检测只覆盖 v1 六槽位（time_range / sales_amount / amount_basis / "
    "aggregation_grain / null_policy / sales_volume），非目标槽位不会触发追问。",
    "EX = 归一化后结果集一致（列序 / 浮点 / NULL），不等于业务正确；结果行未落盘，页面只保留行数与哈希。",
    "所有指标来自 artifacts/runs/ 的落盘产物；页面不调用模型、不重跑沙箱，重算会漂移且不可复现。",
)

ATTRIBUTION_LINES: tuple[str, ...] = (
    "确定性规则打标，每题只取一个主标签。",
    "优先级：时间口径 → 聚合粒度 → 过滤条件 → 列 / 表引用 → 结果形状；只有无法细化时才用表集合差异。",
    "时间谓词先做语义归一化；无法判定记 unknown_semantic。",
)


class EvidenceError(ValueError):
    """请求的证据不可用：run_id 非法、产品缺失或不是 dev 正式运行。"""


class RunNotFoundError(EvidenceError):
    """run_id 合法但磁盘上找不到对应目录。"""


@dataclass(frozen=True)
class RunFiles:
    run_id: str
    run: dict[str, Any]
    summary: dict[str, Any]
    directory: Path


def list_runs(root: Path | None = None) -> list[dict[str, Any]]:
    """列出可展示的 run：已完成、dev 全量、run.json 与 summary.json 齐全。"""
    base = _root(root)
    if not base.is_dir():
        return []

    runs: list[dict[str, Any]] = []
    for entry in sorted(base.iterdir(), reverse=True):
        if not entry.is_dir() or RUN_ID_PATTERN.match(entry.name) is None:
            continue
        run = _read_json_optional(entry / "run.json")
        summary = _read_json_optional(entry / "summary.json")
        if run is None or summary is None or not _is_dev_completed(run):
            continue
        dataset = run.get("dataset") or {}
        if dataset.get("sample_count") != DEV_FULL_COUNT:
            continue
        if not (entry / "items.jsonl").is_file():
            continue
        model = run.get("model") or {}
        runs.append(
            {
                "run_id": entry.name,
                "stage": run.get("stage"),
                "finished_at": run.get("finished_at"),
                "split": dataset.get("split"),
                "sample_count": dataset.get("sample_count"),
                "dataset_sha256": dataset.get("sha256"),
                "model": model.get("name"),
                "seed": model.get("seed"),
                "temperature": model.get("temperature"),
                "ex": summary.get("ex_final", summary.get("ex")),
                "total": summary.get("total"),
                "ex_rate": summary.get("ex_final_rate", summary.get("ex_rate")),
                "clarify_enabled": bool((run.get("clarify") or {}).get("enabled")),
                "repair_enabled": bool((run.get("repair") or {}).get("enabled")),
            }
        )
    return runs


def build_evidence(
    run_id: str | None = None,
    baseline_run_id: str | None = None,
    *,
    root: Path | None = None,
) -> dict[str, Any]:
    """组装证据页数据；``run_id`` 为空时取最新 dev run。"""
    base = _root(root)
    available = list_runs(base)
    if not available:
        raise EvidenceError("artifacts/runs/ 下没有可展示的 dev 完整 run")

    selected = run_id or available[0]["run_id"]
    if baseline_run_id and baseline_run_id == selected:
        raise EvidenceError("基线 run 不能与当前 run 相同")
    files = _load_run(base, selected)
    records = _read_records(files.directory / "items.jsonl")
    if not records:
        raise EvidenceError(f"{selected} 的 items.jsonl 为空，无法展示证据")

    layout = _layout(files.run)
    false_clarify = _false_clarify(records, files.summary)
    demos = _build_demos(records, files.run)

    comparison = None
    if baseline_run_id:
        comparison = paired_comparison(baseline_run_id, selected, root=base)

    return {
        "run": _run_meta(files),
        "available_runs": available,
        "boundary": {
            "summary": BOUNDARY_SUMMARY,
            "statements": list(BOUNDARY_STATEMENTS),
            "meta": _boundary_meta(files),
        },
        "cards": _cards(files, false_clarify, layout),
        "attribution": {
            "lines": list(ATTRIBUTION_LINES),
            "counts": _sorted_counts(files.summary.get("attribution") or {}),
        },
        "false_clarify": false_clarify,
        "clarify": _clarify_block(files.summary.get("clarify") or {}),
        "repair": _repair_block(files.summary.get("repair") or {}),
        "demos": demos,
        "comparison": comparison,
        "method": {
            "false_clarify": (
                "分母是该 run 的 dev Clear 全量（分层全量，不抽样）；判定口径：Clear 样本被检测为"
                "歧义（divergent）或实际进入追问（asked_slot 非空）任一即计 1；检测空间仅 v1 六槽位。"
                "0/N 只说明该空间内未发生，按 rule of three 补上界 ≈ 3/N。"
            ),
            "comparison": (
                "同 dev 集逐题配对，只报翻转（失败→正确 / 正确→失败）与净变化；配对前校验数据集"
                "sha256、模型名、seed、温度、数据库快照与代码 hash 一致（stage 是实验变量，允许不同）；"
                f"bootstrap 按题重采样 {BOOTSTRAP_RESAMPLES} 次取 95% 区间（seed={BOOTSTRAP_SEED}）；"
                "llm_error 单列不计对错；n 不足标 insufficient_sample，不给百分比。"
            ),
            "attribution": "归因标签口径见上方三行；本页不展示完整长表。",
            "context": (
                f"当前 schema / 检索状态按阶段计划冻结：A2 未触发、A3 未启用，澄清协议 "
                f"{clarification_protocol_hash()[:12]}…（{len(CLARIFICATION_SLOTS)} 槽位）。"
            ),
        },
    }


def paired_comparison(
    baseline_run_id: str,
    candidate_run_id: str,
    *,
    root: Path | None = None,
) -> dict[str, Any]:
    """按样本 ID 对两个 dev run 做配对比较。"""
    base = _root(root)
    baseline = _load_run(base, baseline_run_id)
    candidate = _load_run(base, candidate_run_id)

    issues = _comparability_issues(baseline.run, candidate.run)
    if issues:
        return _unavailable(baseline_run_id, candidate_run_id, issues)

    baseline_records = _read_records(baseline.directory / "items.jsonl")
    candidate_records = _read_records(candidate.directory / "items.jsonl")
    if set(baseline_records) != set(candidate_records):
        return _unavailable(
            baseline_run_id,
            candidate_run_id,
            ["两次运行的样本 ID 集合不一致，不能配对比较"],
        )

    ids = sorted(baseline_records)
    llm_error_ids = [
        sample_id
        for sample_id in ids
        if _is_llm_error(baseline_records[sample_id])
        or _is_llm_error(candidate_records[sample_id])
    ]
    usable = [sample_id for sample_id in ids if sample_id not in llm_error_ids]

    baseline_ex = {sample_id: _ex(baseline_records[sample_id]) for sample_id in usable}
    candidate_ex = {sample_id: _ex(candidate_records[sample_id]) for sample_id in usable}
    counts = _paired_counts(usable, baseline_ex, candidate_ex)
    insufficient = len(usable) < INSUFFICIENT_THRESHOLD

    ci = None
    rates = None
    if not insufficient and usable:
        low, high = _bootstrap_ex_diff(
            usable, baseline_ex, candidate_ex, seed=BOOTSTRAP_SEED
        )
        ci = {
            "low": round(low, 4),
            "high": round(high, 4),
            "resamples": BOOTSTRAP_RESAMPLES,
            "seed": BOOTSTRAP_SEED,
        }
        base_rate = sum(baseline_ex.values()) / len(usable)
        cand_rate = sum(candidate_ex.values()) / len(usable)
        rates = {
            "baseline": round(base_rate, 4),
            "candidate": round(cand_rate, 4),
            "delta": round(cand_rate - base_rate, 4),
        }

    return {
        "available": True,
        "issues": [],
        "baseline_run_id": baseline_run_id,
        "run_id": candidate_run_id,
        "baseline_stage": baseline.run.get("stage"),
        "stage": candidate.run.get("stage"),
        "pair_total": len(ids),
        "usable": len(usable),
        "insufficient_sample": insufficient,
        "counts": counts,
        "rates": rates,
        "ci": ci,
        "llm_error_ids": llm_error_ids,
        "fixed": [
            _flip(baseline_records[sample_id], candidate_records[sample_id], "baseline")
            for sample_id in usable
            if not baseline_ex[sample_id] and candidate_ex[sample_id]
        ],
        "regressed": [
            _flip(baseline_records[sample_id], candidate_records[sample_id], "candidate")
            for sample_id in usable
            if baseline_ex[sample_id] and not candidate_ex[sample_id]
        ],
    }


def _root(root: Path | None) -> Path:
    return Path(root) if root is not None else Path(get_settings().artifacts_dir)


def _load_run(base: Path, run_id: str) -> RunFiles:
    directory = _run_dir(base, run_id)
    run = _read_json(directory / "run.json")
    summary = _read_json(directory / "summary.json")
    if not _is_dev_completed(run):
        raise EvidenceError(f"{run_id} 不是已完成的 dev 正式运行，不能作为证据")
    return RunFiles(run_id=run_id, run=run, summary=summary, directory=directory)


def _run_dir(base: Path, run_id: str) -> Path:
    if not run_id or RUN_ID_PATTERN.match(run_id) is None:
        raise EvidenceError(f"run_id 不合法: {run_id!r}")
    root = base.resolve()
    directory = (root / run_id).resolve()
    if directory.parent != root:
        raise EvidenceError(f"run_id 越界: {run_id!r}")
    if not directory.is_dir():
        raise RunNotFoundError(f"找不到 run: {run_id}")
    return directory


def _is_dev_completed(run: dict[str, Any]) -> bool:
    dataset = run.get("dataset") or {}
    return (
        run.get("history") == "completed"
        and dataset.get("split") == "dev"
        and dataset.get("sample_count") == DEV_FULL_COUNT
    )


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise EvidenceError(f"{path} 必须是 JSON 对象")
    return value


def _read_json_optional(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        return _read_json(path)
    except (OSError, ValueError):
        return None


def _read_records(path: Path) -> dict[str, dict[str, Any]]:
    if not path.is_file():
        return {}
    records: dict[str, dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        sample = record.get("sample") or {}
        sample_id = sample.get("id")
        if not sample_id:
            continue
        if sample.get("split") != "dev":
            # 证据页只服务 dev；test 样本即使误入产物也不展示。
            continue
        records[str(sample_id)] = record
    return records


def _run_meta(files: RunFiles) -> dict[str, Any]:
    run = files.run
    dataset = run.get("dataset") or {}
    model = run.get("model") or {}
    code = run.get("code") or {}
    database = run.get("database") or {}
    return {
        "run_id": files.run_id,
        "stage": run.get("stage"),
        "finished_at": run.get("finished_at"),
        "split": dataset.get("split"),
        "sample_count": dataset.get("sample_count"),
        "dataset_sha256": dataset.get("sha256"),
        "model": model.get("name"),
        "seed": model.get("seed"),
        "temperature": model.get("temperature"),
        "business_semantics_version": code.get("business_semantics_version"),
        "business_semantics_hash": code.get("business_semantics_hash"),
        "system_prompt_hash": code.get("system_prompt_hash"),
        "schema_hash": code.get("schema_hash"),
        "database_manifest_sha256": database.get("manifest_sha256"),
        "max_rows": database.get("max_rows"),
        "clarify_enabled": bool((run.get("clarify") or {}).get("enabled")),
        "repair_enabled": bool((run.get("repair") or {}).get("enabled")),
    }


def _boundary_meta(files: RunFiles) -> list[dict[str, Any]]:
    meta = _run_meta(files)
    model = files.run.get("model") or {}
    return [
        {"label": "run_id", "value": meta["run_id"]},
        {"label": "stage", "value": meta["stage"]},
        {"label": "split / 样本量", "value": f"{meta['split']} / {meta['sample_count']}"},
        {"label": "模型", "value": meta["model"]},
        {"label": "seed", "value": model.get("seed")},
        {"label": "温度", "value": model.get("temperature")},
        {"label": "数据集 sha256", "value": meta["dataset_sha256"]},
    ]


def _layout(run: dict[str, Any]) -> dict[str, Any]:
    clarify = run.get("clarify") or {}
    repair = run.get("repair") or {}
    return {
        "clarify_max_turns": clarify.get("max_turns"),
        "repair_max_repairs": repair.get("max_repairs"),
    }


def _false_clarify(
    records: dict[str, dict[str, Any]], summary: dict[str, Any]
) -> dict[str, Any]:
    clear_total = int(((summary.get("by_category") or {}).get("clear") or {}).get("total") or 0)
    triggered_ids = [
        record["sample"]["id"]
        for record in records.values()
        if record["sample"].get("category") == "clear" and _clarify_triggered(record)
    ]
    denominator = clear_total or len(records) or 1
    return {
        "count": len(triggered_ids),
        "clear_total": clear_total,
        "ids": sorted(triggered_ids),
        "rate": round(len(triggered_ids) / denominator, 4),
        # rule of three：0/N 时真实误报率 95% 上界约 3/N。
        "upper_bound": round(3 / denominator, 4),
        "sample_rule": "dev Clear 分层全量，不抽样",
        "criterion": "Clear 样本被检测为歧义（divergent）或实际进入追问（asked_slot 非空）任一计 1",
        "detection_space": "仅 v1 六槽位，非目标槽位不触发",
    }


def _clarify_triggered(record: dict[str, Any]) -> bool:
    """与 scripts/score_m2.py 的 ``_triggered`` 保持同一口径。"""
    clarify = record.get("clarify") or {}
    detection = clarify.get("detection")
    divergent = isinstance(detection, dict) and bool(detection.get("divergent"))
    return divergent or clarify.get("asked_slot") is not None


def _clarify_block(clarify: dict[str, Any]) -> dict[str, Any]:
    outcomes = clarify.get("oracle_outcomes") or {}
    reasons = clarify.get("terminated_reasons") or {}
    return {
        "enabled": bool(clarify.get("enabled")),
        "items": clarify.get("items"),
        "detected": clarify.get("detected"),
        "divergent": clarify.get("divergent"),
        "asked": clarify.get("asked"),
        "matched": outcomes.get("matched"),
        "wrong_slot": outcomes.get("wrong_slot"),
        "terminated_reasons": reasons,
        "degraded": clarify.get("degraded"),
        "avg_turns_all": clarify.get("avg_turns_all"),
        "avg_turns_asked": clarify.get("avg_turns_asked"),
    }


def _repair_block(repair: dict[str, Any]) -> dict[str, Any]:
    return {
        "enabled": bool(repair.get("enabled")),
        "items": repair.get("items"),
        "triggered": repair.get("triggered"),
        "recovered": repair.get("recovered"),
        "ex_repaired": repair.get("ex_repaired"),
        "regressed": repair.get("regressed"),
        "stop_reasons": repair.get("stop_reasons") or {},
        "insufficient_sample": bool(repair.get("insufficient_sample")),
    }


def _cards(
    files: RunFiles,
    false_clarify: dict[str, Any],
    layout: dict[str, Any],
) -> list[dict[str, Any]]:
    summary = files.summary
    run_id = files.run_id
    total = int(summary.get("total") or 0)
    ex_final = summary.get("ex_final", summary.get("ex"))
    ex_rate = summary.get("ex_final_rate", summary.get("ex_rate"))
    clarity = summary.get("clarify") or {}
    repair = summary.get("repair") or {}

    false_note = (
        f"0/N 上界 ≤ {_pct(false_clarify['upper_bound'])}（rule of three）· "
        f"{false_clarify['sample_rule']} · {false_clarify['detection_space']}"
        if false_clarify["count"] == 0
        else (
            f"{false_clarify['criterion']} · {false_clarify['sample_rule']} · "
            f"{false_clarify['detection_space']}"
        )
    )
    cards = [
        {
            "key": "ex",
            "label": "EX@final",
            "value": f"{ex_final} / {total}",
            "rate": _pct(ex_rate),
            "denominator": total,
            "run_id": run_id,
            "note": "EX = 归一化结果集一致，不等于业务正确",
        },
        {
            "key": "execution",
            "label": "执行通过率",
            "value": f"{summary.get('execution_ok')} / {total}",
            "rate": _pct(summary.get("execution_rate")),
            "denominator": total,
            "run_id": run_id,
            "note": "gold 错误数 " + str(summary.get("gold_errors")),
        },
        {
            "key": "false_clarify",
            "label": "Clear 误追问",
            "value": f"{false_clarify['count']} / {false_clarify['clear_total']}",
            "rate": _pct(false_clarify["rate"]),
            "denominator": false_clarify["clear_total"],
            "run_id": run_id,
            "note": false_note,
        },
    ]

    if clarity.get("enabled"):
        cards.append(
            {
                "key": "clarify",
                "label": "澄清",
                "value": f"追问 {clarity.get('asked')} / {total}",
                "rate": None,
                "denominator": total,
                "run_id": run_id,
                "note": (
                    f"检测分歧 {clarity.get('divergent')} · "
                    f"matched {((clarity.get('oracle_outcomes') or {}).get('matched'))} / "
                    f"wrong_slot {((clarity.get('oracle_outcomes') or {}).get('wrong_slot'))} · "
                    f"最多 {layout.get('clarify_max_turns')} 轮"
                ),
            }
        )

    if repair.get("enabled"):
        insufficient = bool(repair.get("insufficient_sample"))
        cards.append(
            {
                "key": "repair",
                "label": "自修复",
                "value": f"触发 {repair.get('triggered')} / 恢复 {repair.get('recovered')}",
                "rate": None,
                "denominator": total,
                "run_id": run_id,
                "note": (
                    f"EX 修复 {repair.get('ex_repaired')} · 退化 {repair.get('regressed')} · "
                    + ("insufficient_sample：只报方向，不给比率" if insufficient else "样本量见 run 汇总")
                ),
            }
        )
    return cards


def _build_demos(
    records: dict[str, dict[str, Any]], run: dict[str, Any]
) -> list[dict[str, Any]]:
    ordered = sorted(records.items())
    repair_hits = [(sid, r) for sid, r in ordered if (r.get("repair") or {}).get("triggered")]
    clear_hits = [(sid, r) for sid, r in ordered if r["sample"].get("category") == "clear"]
    ambiguous_hits = [
        (sid, r)
        for sid, r in ordered
        if r["sample"].get("category") == "ambiguous"
        and (r.get("clarify") or {}).get("asked_slot") is not None
    ]

    picks: list[tuple[str, dict[str, Any]]] = []
    normal = next(
        ((sid, r) for sid, r in clear_hits if _ex(r) and not (r.get("repair") or {}).get("triggered")),
        clear_hits[0] if clear_hits else None,
    )
    if normal is not None:
        picks.append(("clear", normal[1]))

    matched = next(
        ((sid, r) for sid, r in ambiguous_hits if _clarify_matched(r)),
        ambiguous_hits[0] if ambiguous_hits else None,
    )
    if matched is not None:
        picks.append(("ambiguous", matched[1]))

    if repair_hits:
        picks.append(("repair", repair_hits[0][1]))

    seen: set[str] = set()
    demos: list[dict[str, Any]] = []
    for kind, record in picks:
        sample_id = record["sample"]["id"]
        if sample_id in seen:
            continue
        seen.add(sample_id)
        demos.append(_demo(kind, record, run))
        if len(demos) >= DEMO_LIMIT:
            break
    return demos


def _clarify_matched(record: dict[str, Any]) -> bool:
    return (record.get("clarify") or {}).get("oracle_outcome") == "matched"


def _demo(kind: str, record: dict[str, Any], run: dict[str, Any]) -> dict[str, Any]:
    sample = record["sample"]
    attempts: list[dict[str, Any]] = list(record.get("attempts") or [])
    final_attempt = attempts[-1] if attempts else {}
    clarify = record.get("clarify") or {}
    final = record.get("final") or {}
    gold = record.get("gold") or {}
    return {
        "id": sample["id"],
        "kind": kind,
        "question": sample.get("question"),
        "understood": {
            "category": sample.get("category"),
            "difficulty": sample.get("difficulty"),
            "scope": sample.get("scope"),
            "tables": list(sample.get("tables") or []),
            "operators": list(sample.get("operators") or []),
            "semantics": [
                {
                    "dimension": item.get("dimension"),
                    "assumption": item.get("assumption"),
                }
                for item in (sample.get("semantics") or [])[:SEMANTICS_LIMIT]
            ],
        },
        "confirm": _confirm_block(record) if kind == "ambiguous" else None,
        "answer": {
            "row_count": final_attempt.get("row_count", gold.get("row_count")),
            "truncated": bool(final_attempt.get("truncated") or gold.get("truncated")),
            "latency_s": final_attempt.get("latency_s"),
            "ex": bool(final.get("ex")),
            "error_code": final.get("error_code"),
            "sql": final.get("sql") or final_attempt.get("sql") or "",
            "note": "评测产物只落盘行数与结果哈希，不保存结果行，因此这里不展示结果表。",
        },
        "groups": {
            "why_clarify": _why_clarify(record, clarify),
            "sql_origin": _sql_origin(record, run),
            "execution_repair": _execution_repair(record, run),
            "verdict": _verdict(record),
        },
    }


def _confirm_block(record: dict[str, Any]) -> dict[str, Any]:
    clarify = record.get("clarify") or {}
    slot = clarify.get("asked_slot") or (clarify.get("detection") or {}).get("slot")
    question: dict[str, Any] | None = None
    if isinstance(slot, str) and slot in CLARIFICATION_SLOTS:
        built = build_question(slot)
        question = {
            "slot": built.slot,
            "question": built.question,
            "options": [
                {
                    "id": option.id,
                    "label": option.label,
                    "interpretation": option.interpretation,
                    "default": option.id == built.default_option_id,
                }
                for option in built.options
            ],
        }

    outcome = clarify.get("oracle_outcome")
    gold_slot = record["sample"].get("ambiguity_slot")
    if outcome == "matched":
        selection = "已按标注意图作答，槽位一致"
    elif outcome == "wrong_slot":
        selection = f"模拟用户按标注槽位 {gold_slot} 作答，与追问槽位不一致"
    else:
        selection = "未记录作答"
    return {
        "asked_slot": slot,
        "gold_slot": gold_slot,
        "oracle_outcome": outcome,
        "selection": selection,
        "selection_note": "产物记录与标注意图是否一致，不落盘具体选项 id。",
        "question": question,
    }


def _why_clarify(record: dict[str, Any], clarify: dict[str, Any]) -> dict[str, Any]:
    detection = clarify.get("detection") or {}
    divergent = bool(detection.get("divergent"))
    candidates = [
        {
            "option_id": candidate.get("option_id"),
            "sql": candidate.get("sql"),
            "execution_ok": candidate.get("execution_ok"),
            "error_code": candidate.get("error_code"),
            "row_count": candidate.get("row_count"),
        }
        for candidate in (detection.get("candidates") or [])
    ]
    return {
        "detection_version": detection.get("version"),
        "slot": detection.get("slot"),
        "divergent": divergent,
        "reason": detection.get("reason"),
        "hit_note": (
            f"命中槽位 {detection.get('slot')}"
            if divergent and detection.get("slot")
            else "未命中槽位（不追问）"
        ),
        "candidates": candidates,
        "divergent_pairs": list(detection.get("divergent_pairs") or []),
        "asked_slot": clarify.get("asked_slot"),
        "terminated_reason": clarify.get("terminated_reason"),
        "max_turns": clarify.get("max_turns"),
    }


def _sql_origin(record: dict[str, Any], run: dict[str, Any]) -> dict[str, Any]:
    final_sql = (record.get("final") or {}).get("sql") or ""
    code = run.get("code") or {}
    model = run.get("model") or {}
    return {
        "trace": trace_sql(final_sql).to_dict(),
        "semantics": [
            {"dimension": item.get("dimension"), "assumption": item.get("assumption")}
            for item in (record["sample"].get("semantics") or [])[:SEMANTICS_LIMIT]
        ],
        "business_semantics_version": code.get("business_semantics_version"),
        "business_semantics_hash": code.get("business_semantics_hash"),
        "system_prompt_hash": code.get("system_prompt_hash"),
        "schema_hash": code.get("schema_hash"),
        "model": model.get("name"),
        "temperature": model.get("temperature"),
        "seed": model.get("seed"),
        "note": "当前运行未启用 schema 检索：表 / 列来自实际执行 SQL 的解析结果，不是召回列表。",
    }


def _execution_repair(record: dict[str, Any], run: dict[str, Any]) -> dict[str, Any]:
    attempts: list[dict[str, Any]] = list(record.get("attempts") or [])
    final_attempt = attempts[-1] if attempts else {}
    final = record.get("final") or {}
    repair = record.get("repair") or {}
    repair_run = run.get("repair") or {}
    repair_detail = None
    if repair.get("triggered"):
        first = attempts[0] if attempts else {}
        repair_detail = {
            "initial_error_code": repair.get("initial_error_code"),
            "first_sql": first.get("sql"),
            "first_error_message": first.get("error_message"),
            "repaired_sql": final.get("sql"),
            "repair_count": repair.get("repair_count"),
            "stop_reason": repair.get("stop_reason"),
            "recovered": bool(repair.get("recovered")),
            "reverted": not bool(repair.get("recovered")),
            "ex_repaired": bool(repair.get("ex_repaired")),
            "max_repairs": repair_run.get("max_repairs"),
        }
    return {
        "attempt_count": final.get("attempt_count", len(attempts)),
        "latency_s": final_attempt.get("latency_s"),
        "row_count": final_attempt.get("row_count"),
        "truncated": bool(final_attempt.get("truncated")),
        "error_code": final.get("error_code"),
        "repair": repair_detail,
    }


def _verdict(record: dict[str, Any]) -> dict[str, Any]:
    final = record.get("final") or {}
    gold = record.get("gold") or {}
    attempts: list[dict[str, Any]] = list(record.get("attempts") or [])
    final_attempt = attempts[-1] if attempts else {}
    attribution = record.get("attribution") or {}
    return {
        "ex": bool(final.get("ex")),
        "failure_type": final.get("failure_type"),
        "attribution": {
            "label": attribution.get("label"),
            "failure_type": attribution.get("failure_type"),
            "source": attribution.get("source"),
            "detail": attribution.get("detail"),
        },
        "gold_sql": gold.get("sql"),
        "final_sql": final.get("sql"),
        "gold_row_count": gold.get("row_count"),
        "final_row_count": final_attempt.get("row_count"),
        "gold_result_hash": gold.get("result_hash"),
        "final_result_hash": final_attempt.get("result_hash"),
        "hash_match": bool(
            gold.get("result_hash")
            and gold.get("result_hash") == final_attempt.get("result_hash")
        ),
        "note": "结果行未落盘，列 / 行级差异不可还原；此处只对比行数、结果哈希与归因标签。",
    }


def _comparability_issues(
    baseline: dict[str, Any], candidate: dict[str, Any]
) -> list[str]:
    issues: list[str] = []
    base_dataset = baseline.get("dataset") or {}
    cand_dataset = candidate.get("dataset") or {}
    if base_dataset.get("sha256") != cand_dataset.get("sha256"):
        issues.append("数据集 sha256 不一致")
    if base_dataset.get("fast_slice") != cand_dataset.get("fast_slice"):
        issues.append("fast 切片配置不一致")
    if base_dataset.get("split") != "dev" or cand_dataset.get("split") != "dev":
        issues.append("只允许比较 dev 运行")
    if not _is_dev_completed(baseline) or not _is_dev_completed(candidate):
        issues.append("只允许比较已完成的 dev 运行")

    base_code = baseline.get("code") or {}
    cand_code = candidate.get("code") or {}
    for key in _PROTECTED_CODE_KEYS:
        if base_code.get(key) != cand_code.get(key):
            issues.append(f"代码配置 {key} 不一致")

    base_db = baseline.get("database") or {}
    cand_db = candidate.get("database") or {}
    if base_db.get("manifest_sha256") != cand_db.get("manifest_sha256"):
        issues.append("数据快照 manifest_sha256 不一致")

    base_model = baseline.get("model") or {}
    cand_model = candidate.get("model") or {}
    for key in _PROTECTED_MODEL_KEYS:
        if base_model.get(key) != cand_model.get(key):
            issues.append(f"模型配置 {key} 不一致")
    return issues


def _unavailable(
    baseline_run_id: str, candidate_run_id: str, issues: Sequence[str]
) -> dict[str, Any]:
    return {
        "available": False,
        "issues": list(issues),
        "baseline_run_id": baseline_run_id,
        "run_id": candidate_run_id,
        "baseline_stage": None,
        "stage": None,
        "pair_total": 0,
        "usable": 0,
        "insufficient_sample": False,
        "counts": {},
        "rates": None,
        "ci": None,
        "llm_error_ids": [],
        "fixed": [],
        "regressed": [],
    }


def _pair_keys(record: dict[str, Any]) -> dict[str, Any]:
    sample = record.get("sample") or {}
    return {"id": sample.get("id"), "question": sample.get("question")}


def _flip(
    baseline_record: dict[str, Any],
    candidate_record: dict[str, Any],
    label_source: str,
) -> dict[str, Any]:
    record = baseline_record if label_source == "baseline" else candidate_record
    attribution = record.get("attribution") or {}
    final = record.get("final") or {}
    item = _pair_keys(record)
    item["label"] = attribution.get("label") or final.get("error_code") or "未归因"
    return item


def _ex(record: dict[str, Any]) -> bool:
    return bool((record.get("final") or {}).get("ex"))


def _is_llm_error(record: dict[str, Any]) -> bool:
    final = record.get("final") or {}
    if str(final.get("error_code") or "").startswith("llm_error"):
        return True
    first = record.get("first_attempt") or {}
    return str(first.get("error_code") or "").startswith("llm_error")


def _paired_counts(
    ids: Iterable[str],
    baseline_ex: dict[str, bool],
    candidate_ex: dict[str, bool],
) -> dict[str, int]:
    counts = {"both_pass": 0, "fixed": 0, "regressed": 0, "both_fail": 0, "net": 0}
    for sample_id in ids:
        base = baseline_ex[sample_id]
        cand = candidate_ex[sample_id]
        if base and cand:
            counts["both_pass"] += 1
        elif base:
            counts["regressed"] += 1
        elif cand:
            counts["fixed"] += 1
        else:
            counts["both_fail"] += 1
    counts["net"] = counts["fixed"] - counts["regressed"]
    return counts


def _bootstrap_ex_diff(
    ids: list[str],
    baseline_ex: dict[str, bool],
    candidate_ex: dict[str, bool],
    *,
    seed: int,
) -> tuple[float, float]:
    """按样本 ID 成对重采样，返回 EX 差值的 95% 百分位区间。"""
    rng = random.Random(seed)
    total = len(ids)
    if total == 0:
        return 0.0, 0.0
    diffs: list[float] = []
    for _ in range(BOOTSTRAP_RESAMPLES):
        sample = [rng.choice(ids) for _ in range(total)]
        diffs.append(
            sum(candidate_ex[i] - baseline_ex[i] for i in sample) / total
        )
    diffs.sort()
    low_index = int((BOOTSTRAP_RESAMPLES - 1) * 0.025)
    high_index = int((BOOTSTRAP_RESAMPLES - 1) * 0.975)
    return diffs[low_index], diffs[high_index]


def _sorted_counts(counts: dict[str, Any]) -> list[dict[str, Any]]:
    items = [(str(label), int(value)) for label, value in counts.items() if isinstance(value, int)]
    items.sort(key=lambda item: (-item[1], item[0]))
    return [{"label": label, "count": count} for label, count in items]


def _pct(value: Any) -> str | None:
    if value is None:
        return None
    return f"{float(value) * 100:.2f}%"


__all__ = [
    "BOUNDARY_STATEMENTS",
    "EvidenceError",
    "RunNotFoundError",
    "build_evidence",
    "list_runs",
    "paired_comparison",
]
