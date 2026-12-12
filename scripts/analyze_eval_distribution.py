"""只读审计 gold 元数据；不加载评测配置、不执行 SQL。

uv run python scripts/analyze_eval_distribution.py --output artifacts/dataset_audits/
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import Counter
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path
from typing import Any

FIELDS = ("category", "difficulty", "split", "scope")
MISSING = "<missing>"


def contingency(left: list[str], right: list[str]) -> dict[str, Any]:
    """原始 Cramér's V；退化表返回 None，附稀疏性诊断。"""
    rows, columns = sorted(set(left)), sorted(set(right))
    counts = Counter(zip(left, right))
    row_totals, col_totals = Counter(left), Counter(right)
    n = len(left)
    expected = [row_totals[r] * col_totals[c] / n for r in rows for c in columns]
    cells = [counts[r, c] for r in rows for c in columns]
    chi2 = sum((o - e) ** 2 / e for o, e in zip(cells, expected))
    denominator = min(len(rows) - 1, len(columns) - 1)
    value = math.sqrt(chi2 / n / denominator) if n and denominator > 0 else None
    return {
        "n": n, "rows": rows, "columns": columns,
        "counts": [[counts[r, c] for c in columns] for r in rows],
        "row_percentages": [
            [100 * counts[r, c] / row_totals[r] for c in columns] for r in rows
        ],
        "cramers_v": value,
        "expected_below_5_fraction": (
            sum(e < 5 for e in expected) / len(expected) if expected else None
        ),
    }


def analyze(samples: Any) -> dict[str, Any]:
    if not isinstance(samples, list):
        raise ValueError("输入必须为题目对象数组")
    normalized = []
    missing = Counter()
    for index, sample in enumerate(samples):
        if not isinstance(sample, dict):
            raise ValueError(f"第 {index + 1} 条不是对象")
        item = {}
        for field in ("id", *FIELDS):
            value = sample.get(field, "global" if field == "scope" else MISSING)
            if not isinstance(value, str) or not value:
                value = MISSING
            missing[field] += value == MISSING
            item[field] = value
        for field in ("tables", "operators"):
            values = sample.get(field)
            if values is None:
                missing[field] += 1
                values = []
            if not isinstance(values, list) or any(not isinstance(v, str) or not v for v in values):
                raise ValueError(f"第 {index + 1} 条的 {field} 必须为非空字符串数组")
            item[field] = set(values)
        normalized.append(item)
    vectors = {f: [s[f] for s in normalized] for f in FIELDS}
    cross = []
    for left, right in combinations(FIELDS, 2):
        cross.append({"left": left, "right": right, **contingency(vectors[left], vectors[right])})
    features, gaps = [], []
    for field in ("tables", "operators"):
        for value in sorted({v for s in normalized for v in s[field]}):
            present = [value in s[field] for s in normalized]
            for target in FIELDS:
                table = contingency(vectors[target], ["yes" if p else "no" for p in present])
                features.append({
                    "feature": f"{field}:{value}", "target": target,
                    "support": sum(present), **table,
                })
                absent = [g for g in table["rows"] if not any(
                    p and t == g for p, t in zip(present, vectors[target])
                )]
                if absent:
                    gaps.append({"feature": f"{field}:{value}", "target": target,
                                 "support": sum(present), "absent_groups": absent})
    ids = Counter(s["id"] for s in normalized if s["id"] != MISSING)
    return {
        "total": len(samples), "unique_ids": len(ids),
        "duplicate_ids": {i: n for i, n in sorted(ids.items()) if n > 1},
        "missing_fields": dict(sorted(missing.items())),
        "distributions": {f: dict(sorted(Counter(v).items())) for f, v in vectors.items()},
        "cross_tabs": cross,
        "feature_associations": sorted(features, key=lambda x: (
            -(x["cramers_v"] if x["cramers_v"] is not None else -1), x["feature"], x["target"])),
        "coverage_gaps": gaps,
    }


def markdown(report: dict[str, Any]) -> str:
    def escape(value: object) -> str:
        return str(value).replace("|", "\\|").replace("\n", " ").replace("\r", " ")

    def table(headers: list[str], rows: list[Any]) -> list[str]:
        return ["| " + " | ".join(map(escape, headers)) + " |",
                "| " + " | ".join("---" for _ in headers) + " |",
                *("| " + " | ".join(map(escape, row)) + " |" for row in rows), ""]

    lines = ["# 数据集分布审计", "", f"生成时间：{report['generated_at']}",
             f"输入：{report['input']}", f"SHA-256：{report['sha256']}", "",
             f"题目数：{report['total']}；唯一有效 ID：{report['unique_ids']}",
             f"重复 ID：{json.dumps(report['duplicate_ids'], ensure_ascii=False)}", "",
             "仅审计元数据；缺省 scope=global。V 为未校正 Cramér’s V，"
             "不是因果或显著性检验；小样本、稀疏列联表及多重筛查均需谨慎解释。"
             "无变异时 V 不可定义。覆盖空缺不自动代表缺陷；封存 test 不据此调整。", "",
             "## 字段缺失", ""]
    lines += table(["字段", "缺失/无效数量"], list(report["missing_fields"].items()))
    lines += ["## 基础分布", ""]
    lines += table(["字段", "分组", "数量"], [
        [field, group, count] for field, groups in report["distributions"].items()
        for group, count in groups.items()])
    for item in report["cross_tabs"]:
        value = item["cramers_v"]
        lines += [f"## {item['left']} × {item['right']}", "",
                  f"V={value:.3f}" if value is not None else "V=N/A", "",
                  "括号内为行内占比。", ""]
        lines += table([item["left"], *item["columns"], "合计"], [
            [label, *(f"{n}（{p:.1f}%）" for n, p in zip(counts, percentages)), sum(counts)]
            for label, counts, percentages in zip(item["rows"], item["counts"], item["row_percentages"])])
    lines += ["## 表、算子关联（按 V 降序）", "",
              "支持数为包含该特征的题数；稀疏比例为期望频数小于 5 的单元格比例。"
              "完整数量与行内占比见同目录 JSON。", ""]
    lines += table(["特征", "关联字段", "支持数 / 总数", "V", "稀疏比例"], [
        [x["feature"], x["target"], f"{x['support']} / {x['n']}",
         f"{x['cramers_v']:.3f}" if x["cramers_v"] is not None else "N/A",
         f"{x['expected_below_5_fraction']:.0%}"] for x in report["feature_associations"]])
    lines += ["## 覆盖空缺", ""]
    lines += table(["特征", "分组字段", "支持数", "未覆盖分组"], [
        [x["feature"], x["target"], x["support"], ", ".join(x["absent_groups"])]
        for x in report["coverage_gaps"]])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path(__file__).resolve().parents[1] / "data/eval/gold.json")
    parser.add_argument("--output", type=Path, help="保存 JSON 与 Markdown 的父目录；省略时只打印报告")
    args = parser.parse_args()
    try:
        raw = args.input.read_bytes()
        report = analyze(json.loads(raw))
    except (OSError, ValueError) as error:
        parser.error(str(error))
    now = datetime.now(timezone.utc)
    report.update({"schema_version": 1, "generated_at": now.isoformat(),
                   "input": str(args.input.resolve()), "sha256": hashlib.sha256(raw).hexdigest()})
    rendered = markdown(report)
    if args.output:
        destination = args.output / f"{now.strftime('%Y%m%dT%H%M%S%fZ')}_{report['sha256'][:12]}"
        destination.mkdir(parents=True, exist_ok=False)
        (destination / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (destination / "report.md").write_text(rendered + "\n", encoding="utf-8")
        print(destination.resolve())
    else:
        print(rendered)


if __name__ == "__main__":
    main()
