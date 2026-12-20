"""生成两个 run 的逐题配对比较报告。

用法：
    uv run python scripts/compare_runs.py <baseline_run_dir> <candidate_run_dir>
    uv run python scripts/compare_runs.py artifacts/runs/<A0> artifacts/runs/<A1> \
        --seed 42 --resamples 2000

报告默认写入候选 run 目录，包含逐题配对、目标归因变化、分层切片、
token / 延迟对比与成对 bootstrap 95% 置信区间。
"""

from __future__ import annotations

import sys
from pathlib import Path

# 脚本直跑时 sys.path[0] 是 scripts/，需把项目根加入才能 import sqlmate
# （环境未将 sqlmate 安装到 site-packages）。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import json
import random
from typing import Any, Iterable

from sqlmate.evaluation.adjudication.noise import classify_signal, noise_band_pp, signal_label

PROTECTED_CODE_KEYS = ("system_prompt_hash", "schema_hash")
PROTECTED_MODEL_KEYS = ("name", "temperature", "seed", "enable_thinking")


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_records(path: Path) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            break
        sample_id = (record.get("sample") or {}).get("id")
        if sample_id:
            records[str(sample_id)] = record
    return records


def _pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def _pp(value: float) -> str:
    sign = "+" if value >= 0 else ""
    return f"{sign}{value * 100:.2f}pp"


def _ex(record: dict[str, Any]) -> bool:
    return bool((record.get("final") or {}).get("ex"))


def _label(record: dict[str, Any]) -> str:
    attribution = record.get("attribution") or {}
    if attribution.get("label"):
        return str(attribution["label"])
    final = record.get("final") or {}
    return str(final.get("error_code") or "未归因")


def _sample_meta(record: dict[str, Any]) -> dict[str, Any]:
    return record.get("sample") or {}


def _clip(text: str, limit: int = 140) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _validate_comparable(
    base_run: dict[str, Any],
    cand_run: dict[str, Any],
    *,
    legacy_content_sha256: str | None = None,
) -> str | None:
    """配对比较前确认数据集与共有配置一致，只允许实验变量不同。

    数据集文件级 sha256 不同时，只有在「恰好一侧缺少内容哈希」且提供的
    ``legacy_content_sha256`` 与另一侧内容哈希一致时才放行——对应 test 拆出
    公开仓库后的文件重打包。返回值非空表示本次比较使用了该迁移声明。
    """
    base_dataset = base_run.get("dataset") or {}
    cand_dataset = cand_run.get("dataset") or {}
    migration_note: str | None = None
    if base_dataset.get("sha256") != cand_dataset.get("sha256"):
        base_content = base_dataset.get("content_sha256")
        cand_content = cand_dataset.get("content_sha256")
        missing = [item is None for item in (base_content, cand_content)]
        if sum(missing) == 1 and legacy_content_sha256:
            if base_content is None:
                base_content = legacy_content_sha256
            else:
                cand_content = legacy_content_sha256
        if not (base_content and cand_content and base_content == cand_content):
            raise ValueError(
                "两次运行的数据集内容不一致，不能配对比较；"
                "若为 test 移出公开仓库导致文件重打包，"
                "请用 --dataset-content-sha256 显式声明 dev 子集内容哈希"
            )
        migration_note = (
            f"数据集文件重打包：文件级 sha256 不同（`{str(base_dataset.get('sha256'))[:12]}…` → "
            f"`{str(cand_dataset.get('sha256'))[:12]}…`），dev 子集内容哈希一致 "
            f"`{str(base_content)[:12]}…`"
        )
    if base_dataset.get("fast_slice") != cand_dataset.get("fast_slice"):
        raise ValueError("两次运行的 fast 切片配置不一致，不能配对比较")
    base_code = base_run.get("code") or {}
    cand_code = cand_run.get("code") or {}
    for key in PROTECTED_CODE_KEYS:
        if base_code.get(key) != cand_code.get(key):
            raise ValueError(f"共享配置 {key} 不一致，不能配对比较")
    base_db = base_run.get("database") or {}
    cand_db = cand_run.get("database") or {}
    if base_db.get("manifest_sha256") != cand_db.get("manifest_sha256"):
        raise ValueError("数据快照 manifest_sha256 不一致，不能配对比较")
    base_model = base_run.get("model") or {}
    cand_model = cand_run.get("model") or {}
    for key in PROTECTED_MODEL_KEYS:
        if base_model.get(key) != cand_model.get(key):
            raise ValueError(f"模型配置 {key} 不一致，不能配对比较")
    return migration_note


def paired_counts(
    ids: Iterable[str],
    base_ex: dict[str, bool],
    cand_ex: dict[str, bool],
) -> dict[str, int]:
    counts = {"total": 0, "both_pass": 0, "both_fail": 0, "fixed": 0, "regressed": 0}
    for sample_id in ids:
        counts["total"] += 1
        base = base_ex[sample_id]
        cand = cand_ex[sample_id]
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


def bootstrap_ex_diff(
    ids: list[str],
    base_ex: dict[str, bool],
    cand_ex: dict[str, bool],
    *,
    seed: int = 42,
    resamples: int = 2000,
) -> tuple[float, float]:
    """按样本 ID 成对重采样，返回 EX 差值的 95% 置信区间。"""
    rng = random.Random(seed)
    total = len(ids)
    if total == 0 or resamples <= 0:
        return 0.0, 0.0
    diffs: list[float] = []
    for _ in range(resamples):
        sample = [rng.choice(ids) for _ in range(total)]
        diff = sum(cand_ex[i] - base_ex[i] for i in sample) / total
        diffs.append(diff)
    diffs.sort()
    low_index = max(0, int((resamples - 1) * 0.025))
    high_index = min(resamples - 1, int((resamples - 1) * 0.975))
    return diffs[low_index], diffs[high_index]


def _overall_table(
    base_summary: dict[str, Any], cand_summary: dict[str, Any]
) -> list[str]:
    base_ex = float(base_summary.get("ex_rate") or 0.0)
    cand_ex = float(cand_summary.get("ex_rate") or 0.0)
    lines = [
        "## 总体指标",
        "",
        "| 指标 | 基线 | 候选 | 变化 |",
        "| --- | ---: | ---: | ---: |",
        f"| EX | {base_summary.get('ex')} / {base_summary.get('total')} | "
        f"{cand_summary.get('ex')} / {cand_summary.get('total')} | "
        f"{cand_summary.get('ex', 0) - base_summary.get('ex', 0):+d} |",
        f"| EX 率 | {_pct(base_ex)} | {_pct(cand_ex)} | {_pp(cand_ex - base_ex)} |",
    ]
    # 4.3.4 起 summary 带 EX@first / EX@final；旧 run 无这些键时整行省略
    if "ex_first" in base_summary or "ex_first" in cand_summary:
        base_first = float(base_summary.get("ex_first_rate") or 0.0)
        cand_first = float(cand_summary.get("ex_first_rate") or 0.0)
        lines.append(
            f"| EX@first | {base_summary.get('ex_first', '—')} / {base_summary.get('total')} | "
            f"{cand_summary.get('ex_first', '—')} / {cand_summary.get('total')} | — |"
        )
        lines.append(
            f"| EX@final | {base_summary.get('ex_final', '—')} / {base_summary.get('total')} | "
            f"{cand_summary.get('ex_final', '—')} / {cand_summary.get('total')} | — |"
        )
        lines.append(
            f"| EX@first 率 | {_pct(base_first)} | {_pct(cand_first)} | "
            f"{_pp(cand_first - base_first)} |"
        )
    lines.extend(
        [
            f"| 执行通过率 | {_pct(float(base_summary.get('execution_rate') or 0))} | "
            f"{_pct(float(cand_summary.get('execution_rate') or 0))} | "
            f"{_pp(float(cand_summary.get('execution_rate') or 0) - float(base_summary.get('execution_rate') or 0))} |",
            f"| gold_error / llm_error | {base_summary.get('gold_errors')} / "
            f"{base_summary.get('llm_errors')} | {cand_summary.get('gold_errors')} / "
            f"{cand_summary.get('llm_errors')} | — |",
            "",
        ]
    )
    return lines


def _transition_table(
    counts: dict[str, int],
    ci: tuple[float, float],
    *,
    seed: int,
    resamples: int,
) -> list[str]:
    return [
        "## 逐题配对",
        "",
        "| 项 | 数量 |",
        "| --- | ---: |",
        f"| 两次都通过 | {counts['both_pass']} |",
        f"| 失败 → 正确 | {counts['fixed']} |",
        f"| 正确 → 失败 | {counts['regressed']} |",
        f"| 两次都失败 | {counts['both_fail']} |",
        f"| 净增 | {counts['net']:+d} |",
        "",
        f"成对 bootstrap（seed={seed}、{resamples} 次）95% CI："
        f"**[{_pp(ci[0])}, {_pp(ci[1])}]**",
        "",
    ]


def _change_list(
    title: str,
    records: list[dict[str, Any]],
    label_header: str,
) -> list[str]:
    lines = [f"## {title}", ""]
    if not records:
        lines.extend(["无。", ""])
        return lines
    lines.extend(
        [
            f"| id | category | difficulty | scope | {label_header} | 问题 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
    )
    for record in records:
        sample = _sample_meta(record)
        lines.append(
            f"| {sample.get('id')} | {sample.get('category')} | "
            f"{sample.get('difficulty')} | {sample.get('scope')} | "
            f"{_label(record)} | {_clip(str(sample.get('question') or ''))} |"
        )
    lines.append("")
    return lines


def _label_changes(
    base_records: dict[str, dict[str, Any]],
    cand_records: dict[str, dict[str, Any]],
) -> list[str]:
    base_counts: dict[str, int] = {}
    cand_counts: dict[str, int] = {}
    for sample_id, record in base_records.items():
        if not _ex(record):
            base_counts[_label(record)] = base_counts.get(_label(record), 0) + 1
        cand = cand_records[sample_id]
        if not _ex(cand):
            cand_counts[_label(cand)] = cand_counts.get(_label(cand), 0) + 1

    labels = sorted(set(base_counts) | set(cand_counts))
    lines = [
        "## 失败归因变化（首轮）",
        "",
        "| 标签 | 基线 | 候选 | 变化 |",
        "| --- | ---: | ---: | ---: |",
    ]
    for label in labels:
        base_count = base_counts.get(label, 0)
        cand_count = cand_counts.get(label, 0)
        lines.append(
            f"| {label} | {base_count} | {cand_count} | {cand_count - base_count:+d} |"
        )
    lines.append("")
    return lines


def _slice_keys(record: dict[str, Any], field: str) -> list[str]:
    """一条样本在某切片维度上归属的 key 列表（operator 一条样本可属多个桶）。"""
    sample = _sample_meta(record)
    if field == "table_count":
        return [str(len(sample.get("tables") or []))]
    if field == "operator":
        operators = sample.get("operators") or []
        return list(operators) if operators else ["untagged"]
    if field == "ambiguity_slot":
        return [sample.get("ambiguity_slot") or "n/a"]
    return [str(sample.get(field) or "unassigned")]


def _slice_table(
    ids: list[str],
    base_records: dict[str, dict[str, Any]],
    cand_records: dict[str, dict[str, Any]],
    field: str,
) -> list[str]:
    groups: dict[str, list[str]] = {}
    for sample_id in ids:
        for key in _slice_keys(base_records[sample_id], field):
            groups.setdefault(key, []).append(sample_id)

    lines = [
        f"### 按 {field}",
        "",
        "| 切片 | 样本数 | 基线 EX | 候选 EX | 变化 | 噪声带 | 判定 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for key in sorted(groups):
        group_ids = groups[key]
        n = len(group_ids)
        base_rate = sum(_ex(base_records[i]) for i in group_ids) / n
        cand_rate = sum(_ex(cand_records[i]) for i in group_ids) / n
        delta_pp = (cand_rate - base_rate) * 100
        nb = noise_band_pp(n)
        verdict = signal_label(classify_signal(delta_pp, n))
        lines.append(
            f"| {key} | {n} | {_pct(base_rate)} | {_pct(cand_rate)} | "
            f"{_pp(cand_rate - base_rate)} | {nb:.2f}pp | {verdict} |"
        )
    lines.append("")
    return lines


def _cost_table(
    base_summary: dict[str, Any], cand_summary: dict[str, Any]
) -> list[str]:
    base_tokens = base_summary.get("tokens") or {}
    cand_tokens = cand_summary.get("tokens") or {}
    return [
        "## 成本与延迟",
        "",
        "| 指标 | 基线 | 候选 |",
        "| --- | ---: | ---: |",
        f"| 输入 tokens | {base_tokens.get('input_tokens')} | {cand_tokens.get('input_tokens')} |",
        f"| 输出 tokens | {base_tokens.get('output_tokens')} | {cand_tokens.get('output_tokens')} |",
        f"| 平均延迟 | {float(base_summary.get('avg_latency_s') or 0):.2f}s | "
        f"{float(cand_summary.get('avg_latency_s') or 0):.2f}s |",
        f"| P50 延迟 | {float(base_summary.get('p50_latency_s') or 0):.2f}s | "
        f"{float(cand_summary.get('p50_latency_s') or 0):.2f}s |",
        f"| P95 延迟 | {float(base_summary.get('p95_latency_s') or 0):.2f}s | "
        f"{float(cand_summary.get('p95_latency_s') or 0):.2f}s |",
        "",
    ]


def build_comparison(
    baseline_dir: Path,
    candidate_dir: Path,
    *,
    seed: int = 42,
    resamples: int = 2000,
    legacy_content_sha256: str | None = None,
) -> str:
    base_run = _read_json(baseline_dir / "run.json")
    cand_run = _read_json(candidate_dir / "run.json")
    base_summary = _read_json(baseline_dir / "summary.json")
    cand_summary = _read_json(candidate_dir / "summary.json")
    base_records = _read_records(baseline_dir / "items.jsonl")
    cand_records = _read_records(candidate_dir / "items.jsonl")

    migration_note = _validate_comparable(
        base_run,
        cand_run,
        legacy_content_sha256=legacy_content_sha256,
    )
    if set(base_records) != set(cand_records):
        raise ValueError("两次运行的样本 ID 集合不一致，不能配对比较")

    ids = sorted(base_records)
    base_ex = {sample_id: _ex(base_records[sample_id]) for sample_id in ids}
    cand_ex = {sample_id: _ex(cand_records[sample_id]) for sample_id in ids}
    counts = paired_counts(ids, base_ex, cand_ex)
    ci = bootstrap_ex_diff(
        ids, base_ex, cand_ex, seed=seed, resamples=resamples
    )

    fixed = [base_records[i] for i in ids if not base_ex[i] and cand_ex[i]]
    regressed = [cand_records[i] for i in ids if base_ex[i] and not cand_ex[i]]

    base_code = base_run.get("code") or {}
    cand_code = cand_run.get("code") or {}
    lines = [
        f"# 配对比较 — {base_run['run_id']} → {cand_run['run_id']}",
        "",
        "| 项 | 基线 | 候选 |",
        "| --- | --- | --- |",
        f"| stage | `{base_run.get('stage')}` | `{cand_run.get('stage')}` |",
        f"| split | `{(base_run.get('dataset') or {}).get('split')}` | "
        f"`{(cand_run.get('dataset') or {}).get('split')}` |",
        f"| 样本数 | {(base_run.get('dataset') or {}).get('sample_count')} | "
        f"{(cand_run.get('dataset') or {}).get('sample_count')} |",
        f"| business_semantics_hash | `{base_code.get('business_semantics_hash')}` | "
        f"`{cand_code.get('business_semantics_hash')}` |",
        "",
    ]
    if migration_note:
        lines.extend([f"> {migration_note}。", ""])
    lines.extend(_overall_table(base_summary, cand_summary))
    n_total = len(ids)
    net_pp = counts["net"] / n_total if n_total else 0.0
    nb_total = noise_band_pp(n_total)
    verdict_total = signal_label(classify_signal(net_pp * 100, n_total))
    lines.extend(
        [
            f"> 净增 {counts['net']:+d} 条 = **{_pp(net_pp)}**；配对噪声带 ≈ "
            f"{nb_total:.2f}pp（n={n_total}）；总体判定：**{verdict_total}**。",
            "> 落在噪声带内的变化不进归因会；只有判为「信号」的切片才是该看的掉点"
            "（方法见 docs/experiment_protocol.md）。",
            "",
            f"> 成对 bootstrap 使用 seed={seed}、重采样 {resamples} 次。",
            "",
        ]
    )
    lines.extend(
        _transition_table(counts, ci, seed=seed, resamples=resamples)
    )
    lines.extend(_change_list("失败 → 正确", fixed, "基线归因"))
    lines.extend(_change_list("正确 → 失败", regressed, "候选归因"))
    lines.extend(_label_changes(base_records, cand_records))
    lines.extend(["## 分层切片（哪张切片掉了）", ""])
    for field in (
        "category",
        "scope",
        "difficulty",
        "table_count",
        "operator",
        "ambiguity_slot",
    ):
        lines.extend(_slice_table(ids, base_records, cand_records, field))
    lines.extend(_cost_table(base_summary, cand_summary))
    lines.extend(
        [
            "## 退化说明",
            "",
            "- 上表 `正确 → 失败` 需逐条人工复核；无法解释的系统性退化不通过 G3。",
            "- 执行类失败优先核对 SQL 作用域 / 别名，语义类失败优先核对口径规则边界。",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="生成两个 run 的配对比较报告")
    parser.add_argument("baseline", type=Path, help="基线 run 目录")
    parser.add_argument("candidate", type=Path, help="候选 run 目录")
    parser.add_argument("--out", type=Path, default=None, help="输出路径")
    parser.add_argument("--seed", type=int, default=42, help="bootstrap seed")
    parser.add_argument("--resamples", type=int, default=2000, help="bootstrap 次数")
    parser.add_argument(
        "--dataset-content-sha256",
        default=None,
        help="历史 run 缺少 dataset.content_sha256 时，显式声明其 dev 子集内容哈希",
    )
    args = parser.parse_args()

    report = build_comparison(
        args.baseline,
        args.candidate,
        seed=args.seed,
        resamples=args.resamples,
        legacy_content_sha256=args.dataset_content_sha256,
    )
    output = args.out or (
        args.candidate / f"comparison_vs_{args.baseline.name}.md"
    )
    output.write_text(report + "\n", encoding="utf-8")
    print(f"已写入 {output}")


if __name__ == "__main__":
    main()
