"""从 artifacts/runs/<run_id>/ 生成 report.md（总体指标、分层、归因、延迟、失败样例）。

用法：
    uv run python scripts/report_run.py artifacts/runs/<run_id>
    uv run python scripts/report_run.py artifacts/runs/<run_id> --samples 6
    uv run python scripts/report_run.py artifacts/runs/<run_id> --ci   # 追加单 run 95% bootstrap 区间
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path
from typing import Any


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_records(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            break
    return records


def _pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def _rate_text(value: Any) -> str:
    """比率渲染；分母为 0 时 summary 写 null，显示为 — 而非 0.00%。"""
    return _pct(value) if isinstance(value, (int, float)) else "—"


def _compact_counts(counts: dict[str, Any]) -> str:
    return "、".join(f"{key} {value}" for key, value in sorted(counts.items())) or "—"


def _layer_table(title: str, layer: dict[str, Any], key_header: str) -> list[str]:
    lines = [
        f"### {title}",
        "",
        f"| {key_header} | 样本数 | EX | EX 率 | 执行通过率 | 噪声带 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for key, block in layer.items():
        nb = block.get("noise_band_pp")
        nb_text = f"{nb:.2f}pp" if isinstance(nb, (int, float)) else "—"
        lines.append(
            f"| {key} | {block['total']} | {block['ex']} | "
            f"{_pct(block['ex_rate'])} | {_pct(block['execution_rate'])} | {nb_text} |"
        )
    lines.append("")
    return lines


def _clip(text: str, limit: int = 220) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _bootstrap_ci(
    flags: list[bool], *, resamples: int, seed: int
) -> tuple[float, float] | None:
    """单 run 的百分位 bootstrap 区间；样本为空返回 None，不臆造区间。"""
    if not flags:
        return None
    rng = random.Random(seed)
    n = len(flags)
    rates: list[float] = []
    for _ in range(resamples):
        hits = sum(1 for _ in range(n) if flags[rng.randrange(n)])
        rates.append(hits / n)
    rates.sort()
    return rates[int(0.025 * resamples)], rates[int(0.975 * resamples) - 1]


def _bootstrap_stat_ci(
    values: list[float],
    *,
    stat: str,
    resamples: int,
    seed: int,
) -> tuple[float, float] | None:
    """对均值 / 分位数做百分位 bootstrap；样本为空或小于 2 返回 None。"""
    if len(values) < 2:
        return None
    rng = random.Random(seed)
    n = len(values)
    stats: list[float] = []
    for _ in range(resamples):
        sample = sorted(values[rng.randrange(n)] for _ in range(n))
        if stat == "mean":
            stats.append(sum(sample) / n)
        elif stat == "p50":
            stats.append(sample[min(n - 1, int(n * 0.5))])
        else:
            stats.append(sample[min(n - 1, int(n * 0.95))])
    stats.sort()
    return stats[int(0.025 * resamples)], stats[int(0.975 * resamples) - 1]


def _final_attempt(record: dict[str, Any]) -> dict[str, Any]:
    """按 clarify.final_turn 取终态轮次；缺字段时回退到最后一轮。

    final.attempt_count 是总轮数，多轮回退时不能用来选终态。
    """
    attempts = record.get("attempts") or []
    if not attempts:
        return {}
    clarify = record.get("clarify") or {}
    turn = clarify.get("final_turn")
    if isinstance(turn, int) and 0 < turn <= len(attempts):
        return attempts[turn - 1]
    return attempts[-1]


def _execution_ok(record: dict[str, Any]) -> bool:
    """执行通过：优先 final 显式字段，旧记录回退到终态轮次。"""
    final = record.get("final") or {}
    if isinstance(final.get("execution_ok"), bool):
        return final["execution_ok"]
    return bool(_final_attempt(record).get("execution_ok"))


def _record_latency(record: dict[str, Any]) -> float | None:
    """逐题延迟：顶层优先；否则多轮求和、单轮取终态轮次。"""
    raw = record.get("latency_s")
    if isinstance(raw, (int, float)):
        return float(raw)
    attempts = record.get("attempts") or []
    if not attempts:
        return None
    if len(attempts) > 1:
        return sum(float(attempt.get("latency_s") or 0.0) for attempt in attempts)
    return float(_final_attempt(record).get("latency_s") or 0.0)


def _latencies(records: list[dict[str, Any]]) -> list[float]:
    values: list[float] = []
    for record in records:
        value = _record_latency(record)
        if value is not None:
            values.append(value)
    return values


def _ci_section(
    records: list[dict[str, Any]], *, resamples: int, seed: int
) -> list[str]:
    """EX、执行率与延迟的 95% 区间；EX 覆盖全部切片，后两者只给总体与类别。"""
    lines = [
        "## 置信区间（单 run 95% bootstrap）",
        "",
        f"> 逐题百分位 bootstrap：seed={seed}、重采样 {resamples} 次；"
        "跨 run 的差值区间用 `scripts/compare_runs.py`。",
        f"> 延迟口径为逐题已记录的模型耗时（单轮=生成，多轮=各轮之和），"
        "不含检索、沙箱排队与网络；P95 在 n<30 时仅作参考。",
        "",
        "### EX",
        "",
        "| 切片 | n | EX | 95% CI |",
        "| --- | ---: | ---: | --- |",
    ]

    def render_rate(
        label: str,
        subset: list[dict[str, Any]],
        getter: Any,
    ) -> None:
        flags = [bool(getter(record)) for record in subset]
        ci = _bootstrap_ci(flags, resamples=resamples, seed=seed)
        if ci is None:
            lines.append(f"| {label} | 0 | — | — |")
            return
        lines.append(
            f"| {label} | {len(flags)} | {_pct(sum(flags) / len(flags))} | "
            f"[{_pct(ci[0])}, {_pct(ci[1])}] |"
        )

    def final_ex(record: dict[str, Any]) -> bool:
        return bool((record.get("final") or {}).get("ex"))

    render_rate("总体", records, final_ex)
    by_field: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for field, title in (
        ("category", "类别"),
        ("scope", "scope"),
        ("difficulty", "难度"),
    ):
        groups: dict[str, list[dict[str, Any]]] = {}
        for record in records:
            key = str(record["sample"].get(field) or "unknown")
            groups.setdefault(key, []).append(record)
        by_field[title] = groups
        for key in sorted(groups):
            render_rate(f"{title}·{key}", groups[key], final_ex)

    lines.extend(
        [
            "",
            "### 执行率",
            "",
            "| 切片 | n | 执行率 | 95% CI |",
            "| --- | ---: | ---: | --- |",
        ]
    )
    render_rate("总体", records, _execution_ok)
    for key in sorted(by_field["类别"]):
        render_rate(f"类别·{key}", by_field["类别"][key], _execution_ok)

    lines.extend(
        [
            "",
            "### 延迟（秒）",
            "",
            "| 切片 | n | 均值 | 均值 95% CI | P50 | P95 | P95 95% CI |",
            "| --- | ---: | ---: | --- | ---: | ---: | --- |",
        ]
    )

    def render_latency(label: str, subset: list[dict[str, Any]]) -> None:
        values = _latencies(subset)
        if len(values) < 2:
            lines.append(f"| {label} | {len(values)} | — | — | — | — | — |")
            return
        ordered = sorted(values)
        mean = sum(values) / len(values)
        # 与 summary.json 的分位数口径一致：index = min(n-1, int(n*q))
        p50 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.5))]
        p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
        mean_ci = _bootstrap_stat_ci(values, stat="mean", resamples=resamples, seed=seed)
        p95_ci = _bootstrap_stat_ci(values, stat="p95", resamples=resamples, seed=seed)
        mean_text = "—" if mean_ci is None else f"[{mean_ci[0]:.2f}s, {mean_ci[1]:.2f}s]"
        p95_text = "—" if p95_ci is None else f"[{p95_ci[0]:.2f}s, {p95_ci[1]:.2f}s]"
        lines.append(
            f"| {label} | {len(values)} | {mean:.2f}s | {mean_text} | "
            f"{p50:.2f}s | {p95:.2f}s | {p95_text} |"
        )

    render_latency("总体", records)
    for key in sorted(by_field["类别"]):
        render_latency(f"类别·{key}", by_field["类别"][key])

    lines.append("")
    return lines


def build_report(
    run_dir: Path,
    samples: int,
    *,
    ci: bool = False,
    resamples: int = 1000,
    seed: int = 42,
) -> str:
    run = _read_json(run_dir / "run.json")
    summary = _read_json(run_dir / "summary.json")
    records = _read_records(run_dir / "items.jsonl")

    model = run["model"]
    dataset = run["dataset"]
    lines: list[str] = [
        f"# 评测报告 — {run['run_id']}",
        "",
        f"- stage：`{run['stage']}`",
        f"- split：`{dataset.get('split') or 'all'}`（样本 {dataset['sample_count']} 条）",
        f"- fast 切片：`{dataset.get('fast_slice') or '无（全量）'}`",
        f"- 数据集 sha256：`{dataset['sha256']}`",
        f"- 生成时间：{run.get('finished_at') or '未完成'}",
        "",
        "## 切片汇总（单 run；信号判定需配对比较：scripts/compare_runs.py）",
        "",
        "> 噪声带 = 3/n pp；单 run 只给阈值，变化是否为信号要与基线配对看。",
        "> 落在噪声带内的切片不进归因会（方法见 docs/experiment_protocol.md）。",
        "",
    ]

    for title, key_header in (
        ("按难度", "difficulty"),
        ("按类别", "category"),
        ("按 scope", "scope"),
        ("单表/多表", "table_count"),
        ("按算子", "operator"),
        ("按歧义槽位", "ambiguity"),
    ):
        layer = summary.get(f"by_{key_header}")
        if layer:
            lines.extend(_layer_table(title, layer, key_header))

    lines.extend(
        [
            "## 总体指标",
            "",
            "| 指标 | 值 |",
            "| --- | ---: |",
            f"| EX | {summary['ex']} / {summary['total']}（{_pct(summary['ex_rate'])}） |",
            f"| EX@first（首轮基线） | {summary.get('ex_first', summary['ex'])} / "
            f"{summary['total']}（{_pct(summary.get('ex_first_rate', summary['ex_rate']))}） |",
            f"| EX@final（澄清后） | {summary.get('ex_final', summary['ex'])} / "
            f"{summary['total']}（{_pct(summary.get('ex_final_rate', summary['ex_rate']))}） |",
            f"| 执行通过率 | {_pct(summary['execution_rate'])} |",
            f"| EX（排除 LLM 错误） | {_pct(summary['ex_rate_excluding_llm_errors'])} |",
            f"| gold_error / llm_error | {summary['gold_errors']} / {summary['llm_errors']} |",
            f"| 平均 / P50 / P95 延迟 | {summary['avg_latency_s']:.2f}s / "
            f"{summary['p50_latency_s']:.2f}s / {summary['p95_latency_s']:.2f}s |",
            f"| tokens（输入 / 输出 / 合计） | {summary['tokens']['input_tokens']} / "
            f"{summary['tokens']['output_tokens']} / {summary['tokens']['total_tokens']} |",
            "",
            "## 配置清单",
            "",
            "| 项 | 值 |",
            "| --- | --- |",
            f"| 模型 | `{model['name']}` |",
            f"| 网关 | `{model['base_url']}` |",
            f"| 温度 / seed | {model['temperature']} / {model['seed']} |",
            f"| thinking | {model['enable_thinking']}（{model.get('thinking_style')}） |",
            f"| system_prompt_hash | `{run['code']['system_prompt_hash']}` |",
            f"| schema_hash | `{run['code']['schema_hash']}` |",
            f"| manifest_sha256 | `{run['database']['manifest_sha256']}` |",
            f"| statement_timeout / max_rows | {run['database']['statement_timeout_ms']}ms / "
            f"{run['database']['max_rows']} |",
            "",
        ]
    )

    if ci:
        lines.extend(_ci_section(records, resamples=resamples, seed=seed))

    clarify = summary.get("clarify") or {}
    if clarify.get("enabled"):
        transitions = summary.get("transitions") or {}
        tokens_split = clarify.get("tokens") or {}
        latency_split = clarify.get("latency_s") or {}
        lines.extend(
            [
                "## 澄清统计",
                "",
                "| 指标 | 值 |",
                "| --- | ---: |",
                f"| 失败 → 正确 / 正确 → 失败 | {transitions.get('fixed', 0)} / "
                f"{transitions.get('regressed', 0)}"
                f"（净增 {transitions.get('net', 0):+d}） |",
                f"| 平均轮数（全体 / 实际追问） | "
                f"{float(clarify.get('avg_turns_all') or 0):.2f} / "
                f"{float(clarify.get('avg_turns_asked') or 0):.2f} |",
                f"| 检测命中 / 分歧 | {clarify.get('detected', 0)} / "
                f"{clarify.get('divergent', 0)} |",
                f"| oracle outcome | {_compact_counts(clarify.get('oracle_outcomes') or {})} |",
                f"| 终止原因 | {_compact_counts(clarify.get('terminated_reasons') or {})}"
                f"（降级 {clarify.get('degraded', 0)}） |",
                f"| tokens（检测 / 首轮 / 澄清轮 / 合计） | "
                f"{(tokens_split.get('detection') or {}).get('total_tokens', 0)} / "
                f"{(tokens_split.get('first_turn') or {}).get('total_tokens', 0)} / "
                f"{(tokens_split.get('clarify_turns') or {}).get('total_tokens', 0)} / "
                f"{(tokens_split.get('total') or {}).get('total_tokens', 0)} |",
                f"| 延迟（检测 / 首轮 / 澄清轮 / 合计） | "
                f"{float(latency_split.get('detection') or 0):.2f}s / "
                f"{float(latency_split.get('first_turn') or 0):.2f}s / "
                f"{float(latency_split.get('clarify_turns') or 0):.2f}s / "
                f"{float(latency_split.get('total') or 0):.2f}s |",
                "",
            ]
        )

    repair = summary.get("repair") or {}
    if repair.get("enabled"):
        by_error = repair.get("by_error") or {}
        rt = repair.get("tokens") or {}
        rl = repair.get("latency_s") or {}
        edge = repair.get("edge") or {}
        lines.extend(
            [
                "## 自修复统计",
                "",
                "| 指标 | 值 |",
                "| --- | ---: |",
                f"| 触发 / 恢复 / EX 修复 / 退化 | "
                f"{repair.get('triggered', 0)} / {repair.get('recovered', 0)} / "
                f"{repair.get('ex_repaired', 0)} / {repair.get('regressed', 0)} |",
                f"| 执行恢复率 / EX 修复率 | "
                f"{_rate_text(repair.get('execution_recovery_rate'))} / "
                f"{_rate_text(repair.get('ex_repair_rate'))} |",
                f"| 停止原因 | {_compact_counts(repair.get('stop_reasons') or {})} |",
                f"| Edge 触发 / 样本不足 | {edge.get('triggered', 0)} / "
                f"{'是' if repair.get('insufficient_sample') else '否'} |",
                f"| tokens（首轮 / 修复轮 / 合计） | "
                f"{(rt.get('first') or {}).get('total_tokens', 0)} / "
                f"{(rt.get('repair') or {}).get('total_tokens', 0)} / "
                f"{(rt.get('total') or {}).get('total_tokens', 0)} |",
                f"| 延迟（首轮 / 修复轮 / 合计） | "
                f"{float(rl.get('first') or 0):.2f}s / "
                f"{float(rl.get('repair') or 0):.2f}s / "
                f"{float(rl.get('total') or 0):.2f}s |",
                "",
            ]
        )
        if by_error:
            lines.extend(
                [
                    "### 首轮错误码 × 修复结果",
                    "",
                    "| 首轮错误 | 触发 | 恢复 | EX 修复 | 执行恢复率 | EX 修复率 | 停止原因 | 样本不足 |",
                    "| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: |",
                ]
            )
            for code, row in sorted(by_error.items()):
                lines.append(
                    f"| {code} | {row['triggered']} | {row['recovered']} | "
                    f"{row['ex_repaired']} | {_rate_text(row['execution_recovery_rate'])} | "
                    f"{_rate_text(row['ex_repair_rate'])} | "
                    f"{_compact_counts(row.get('stop_reasons') or {})} | "
                    f"{'是' if row.get('insufficient_sample') else '否'} |"
                )
            lines.append("")

    lines.extend(["## 失败归因（首轮）", ""])
    attribution = summary.get("attribution") or {}
    if attribution:
        lines.extend(["| 标签 | 次数 |", "| --- | ---: |"])
        for label, count in sorted(attribution.items(), key=lambda kv: -kv[1]):
            lines.append(f"| {label} | {count} |")
    else:
        lines.append("无失败样本。")
    lines.extend(["", f"语义失败 {summary['semantic_failures']} 条，"
                      f"其中未能归因 {summary['unknown_semantic']} 条；"
                      f"`ambiguous_intent` 命中 {summary.get('ambiguous_intent_hits', 0)} 条。", ""])

    failures = [r for r in records if not r["final"]["ex"]]
    if failures and samples > 0:
        lines.extend([f"## 主要失败样例（前 {min(samples, len(failures))} 条）", ""])
        for record in failures[:samples]:
            sample = record["sample"]
            first = record["first_attempt"]
            final = record["final"]
            attribution_block = first.get("attribution") or {}
            label = attribution_block.get("label")
            reason = attribution_block.get("detail") or first.get("error_code") or ""
            reason_text = f"{label}（{reason}）" if label and reason else (label or reason or "未归因")
            entry = [
                f"### {sample['id']}（{sample['category']}）",
                "",
                f"- 问题：{_clip(sample['question'])}",
                f"- 归因：{reason_text}",
                f"- 预测：`{_clip(first.get('sql') or '', 240)}`",
            ]
            if final.get("sql") and final.get("sql") != first.get("sql"):
                entry.append(f"- 最终 SQL：`{_clip(final['sql'], 240)}`")
            entry.extend([f"- gold：`{_clip(record['gold']['sql'], 240)}`", ""])
            lines.extend(entry)

    lines.extend(
        [
            "## 产物",
            "",
            "- `run.json`：运行元信息与冻结哈希",
            "- `summary.json`：汇总指标与分层切片",
            "- `items.jsonl`：逐题记录（SQL、结果哈希、延迟、tokens、归因）",
            "- `failures.md`：失败明细（首轮基线）",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="根据 run 目录生成 report.md")
    parser.add_argument("run_dir", type=Path, help="artifacts/runs/<run_id>")
    parser.add_argument("--samples", type=int, default=8, help="报告内列出的失败样例数")
    parser.add_argument(
        "--ci", action="store_true", help="追加单 run 95% bootstrap 区间（总体 / 类别 / scope / 难度）"
    )
    parser.add_argument("--resamples", type=int, default=1000, help="bootstrap 重采样次数")
    parser.add_argument("--seed", type=int, default=42, help="bootstrap seed")
    args = parser.parse_args()

    report = build_report(
        args.run_dir,
        args.samples,
        ci=args.ci,
        resamples=args.resamples,
        seed=args.seed,
    )
    output = args.run_dir / "report.md"
    output.write_text(report + "\n", encoding="utf-8")
    print(f"已写入 {output}")


if __name__ == "__main__":
    main()
