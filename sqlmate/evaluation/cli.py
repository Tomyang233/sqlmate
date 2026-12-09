"""最小评测入口。

运行：
    uv run python -m sqlmate.evaluation.cli
    uv run python -m sqlmate.evaluation.cli --limit 5
    uv run python -m sqlmate.evaluation.cli --file data/eval/gold.json --split dev --stage m0  # 阶段 2 M0 基线
    uv run python -m sqlmate.evaluation.cli --file data/eval/gold.json --split dev --stage m1 \\
        --business-semantics                                                  # 阶段 3 A1 口径组
    uv run python -m sqlmate.evaluation.cli --file data/eval/gold.json      # 含 test 时会拒绝，必须显式 --split
    uv run python -m sqlmate.evaluation.cli --no-save
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..settings import get_settings
from .dataset import SPLITS
from .runner import evaluate_file, summarize


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="运行 Text-to-SQL 评测")
    parser.add_argument(
        "--file",
        default=str(Path(__file__).resolve().parents[2] / "data" / "eval" / "smoke.json"),
        help="gold 样本 JSON 路径",
    )
    parser.add_argument("--limit", type=int, default=None, help="只跑前 N 条（split 过滤后截断）")
    parser.add_argument(
        "--split",
        choices=SPLITS,
        default=None,
        help="只跑指定切分；dev=阶段基线，test 已封存只在最终版显式传",
    )
    parser.add_argument(
        "--stage",
        default="diag",
        help="实验阶段标签，写入 run.json；diag=诊断/冒烟（默认），阶段基线显式传 m0/m1/m2/m3",
    )
    parser.add_argument("--no-save", action="store_true", help="不落盘运行产物")
    parser.add_argument("--run-dir", default=None, help="指定产物目录")
    parser.add_argument(
        "--resume",
        action="store_true",
        help="续跑 --run-dir：跳过 items.jsonl 中已完成的样本，汇总仍按全量重算",
    )
    parser.add_argument(
        "--business-semantics",
        action="store_true",
        help="A1 口径组：将统一业务口径注入 user prompt；默认关闭以复现 M0 prompt",
    )
    parser.add_argument("--json", action="store_true", help="只输出 JSON 汇总")
    args = parser.parse_args(argv)

    if args.resume and not args.run_dir:
        parser.error("--resume 需要配合 --run-dir 指定已有运行目录")
    if args.resume and args.no_save:
        parser.error("--resume 不能与 --no-save 同时使用")

    settings = get_settings()
    save = settings.save_artifacts and not args.no_save

    created: list[Path] = []
    results = evaluate_file(
        args.file,
        limit=args.limit,
        split=args.split,
        stage=args.stage,
        save=save,
        run_dir=args.run_dir,
        resume=args.resume,
        business_semantics=args.business_semantics,
        on_run_created=created.append,
    )
    summary = summarize(results)

    if not args.json:
        print()
    for run_dir in created:
        print(f"artifacts: {run_dir}", file=sys.stderr if args.json else sys.stdout)
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    for result in results:
        if not result.ex:
            print(f"\n--- {result.id} 失败 ---")
            print(f"question: {result.question}")
            print(f"predicted: {result.predicted_sql}")
            print(f"gold: {result.gold_sql}")
            print(f"error: {result.error_code}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
