"""gold 集合执行校验。

每条 gold SQL 必须满足：
1. 在沙箱中执行成功；
2. 结果未被沙箱行数上限截断；
3. 连续两次执行结果集等价（静态快照下可复现）；
4. ambiguous 样本的候选 SQL 均可执行，且至少两条结果不同。

运行：
    uv run python -m sqlmate.evaluation.dataset.validate
    uv run python -m sqlmate.evaluation.dataset.validate --file data/eval/gold.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ...execution.sandbox import execute_sql
from ..adjudication.compare import compare_result_sets
from .dataset import EvalSample, load_samples


@dataclass
class GoldCheck:
    id: str
    ok: bool
    row_count: int = 0
    result_hash: str = ""
    reasons: list[str] = field(default_factory=list)


def _result_hash(columns: list[str], rows: list[tuple[Any, ...]]) -> str:
    """对结果集内容做与行序无关的摘要，用于实验记录。"""
    payload = {
        "columns": columns,
        "rows": sorted(repr(row) for row in rows),
    }
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def check_sample(sample: EvalSample) -> GoldCheck:
    first = execute_sql(sample.gold_sql)
    if not first.ok:
        return GoldCheck(
            id=sample.id,
            ok=False,
            reasons=[f"执行失败[{first.error_code}]: {first.error_message}"],
        )

    reasons: list[str] = []
    if first.truncated:
        reasons.append("结果超过沙箱行数上限，已被截断")

    second = execute_sql(sample.gold_sql)
    if not second.ok:
        reasons.append(f"第二次执行失败[{second.error_code}]: {second.error_message}")
    else:
        comparison = compare_result_sets(
            first.columns, first.rows, second.columns, second.rows
        )
        if not comparison.equal:
            reasons.append(f"两次执行结果不一致: {comparison.reason}")

    if sample.ambiguity is not None:
        candidate_results = []
        for index, candidate_sql in enumerate(sample.ambiguity.candidate_sqls, start=1):
            candidate = execute_sql(candidate_sql)
            if not candidate.ok:
                reasons.append(
                    f"候选 SQL {index} 执行失败[{candidate.error_code}]: {candidate.error_message}"
                )
            elif candidate.truncated:
                reasons.append(f"候选 SQL {index} 结果被截断")
            else:
                candidate_results.append(candidate)

        if len(candidate_results) == len(sample.ambiguity.candidate_sqls):
            first_candidate = candidate_results[0]
            all_same = all(
                compare_result_sets(
                    first_candidate.columns,
                    first_candidate.rows,
                    other.columns,
                    other.rows,
                ).equal
                for other in candidate_results[1:]
            )
            if all_same:
                reasons.append("候选 SQL 结果完全相同，不构成歧义")

    return GoldCheck(
        id=sample.id,
        ok=not reasons,
        row_count=first.row_count,
        result_hash=_result_hash(first.columns, first.rows),
        reasons=reasons,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="校验 gold SQL 可执行性与结果稳定性")
    parser.add_argument(
        "--file",
        default=str(Path(__file__).resolve().parents[2] / "data" / "eval" / "dev.json"),
        help="gold 样本 JSON 路径（公开仓库只有 dev 子集）",
    )
    args = parser.parse_args()

    samples = load_samples(args.file)
    checks = []
    for index, sample in enumerate(samples, start=1):
        check = check_sample(sample)
        checks.append(check)
        mark = "PASS" if check.ok else "FAIL"
        print(f"[{index}/{len(samples)}] {sample.id} {mark} rows={check.row_count} hash={check.result_hash}")
        for reason in check.reasons:
            print(f"    {reason}")

    failed = [check for check in checks if not check.ok]
    print()
    print(
        json.dumps(
            {
                "file": args.file,
                "total": len(checks),
                "passed": len(checks) - len(failed),
                "failed": len(failed),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
