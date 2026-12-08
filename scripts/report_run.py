"""从 artifacts/runs/<run_id>/ 生成 report.md（总体指标、分层、归因、延迟、失败样例）。

用法：
    uv run python scripts/report_run.py artifacts/runs/<run_id>
    uv run python scripts/report_run.py artifacts/runs/<run_id> --samples 6
"""

from __future__ import annotations

import argparse
import json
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


def _layer_table(title: str, layer: dict[str, Any], key_header: str) -> list[str]:
    lines = [
        f"### {title}",
        "",
        f"| {key_header} | 样本数 | EX | EX 率 | 执行通过率 |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for key, block in layer.items():
        lines.append(
            f"| {key} | {block['total']} | {block['ex']} | "
            f"{_pct(block['ex_rate'])} | {_pct(block['execution_rate'])} |"
        )
    lines.append("")
    return lines


def _clip(text: str, limit: int = 220) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def build_report(run_dir: Path, samples: int) -> str:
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
        f"- 数据集 sha256：`{dataset['sha256']}`",
        f"- 生成时间：{run.get('finished_at') or '未完成'}",
        "",
        "## 总体指标",
        "",
        "| 指标 | 值 |",
        "| --- | ---: |",
        f"| EX | {summary['ex']} / {summary['total']}（{_pct(summary['ex_rate'])}） |",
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

    for title, key_header in (
        ("按类别", "category"),
        ("按 scope", "scope"),
        ("按难度", "difficulty"),
        ("按涉及表数量", "table_count"),
    ):
        layer = summary.get(f"by_{key_header}")
        if layer:
            lines.extend(_layer_table(title, layer, key_header))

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
    args = parser.parse_args()

    report = build_report(args.run_dir, args.samples)
    output = args.run_dir / "report.md"
    output.write_text(report + "\n", encoding="utf-8")
    print(f"已写入 {output}")


if __name__ == "__main__":
    main()
