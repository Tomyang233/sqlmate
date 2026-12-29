"""最小评测入口。

运行：
    uv run python -m sqlmate.evaluation.cli
    uv run python -m sqlmate.evaluation.cli --limit 5
    uv run python -m sqlmate.evaluation.cli --file data/eval/dev.json --split dev --stage m0  # 阶段 2 M0 基线
    uv run python -m sqlmate.evaluation.cli --file data/eval/dev.json --split dev --stage m1 \\
        --business-semantics                                                  # 阶段 3 A1 口径组
    uv run python -m sqlmate.evaluation.cli --file data/eval/dev.json      # 含 test 时会拒绝，必须显式 --split
    uv run python -m sqlmate.evaluation.cli --no-save
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from sqlmate.agent.clarify.loop import MAX_TURNS
from sqlmate.agent.repair.protocol import MAX_REPAIRS
from sqlmate.execution.snapshot import SnapshotProbeError, probe_snapshot
from ..settings import get_settings, load_env_files
from .dataset.dataset import SPLITS
from .runner import TokenBudgetExceeded, evaluate_file
from .summary import summarize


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
        help="实验阶段标签，写入 run.json；diag=诊断/冒烟（默认），阶段基线显式传 m0/m1/m2/m3，启用 RAG 传 v2-rag",
    )
    parser.add_argument("--planning", action="store_true", help="启用规划并记录轨迹，需配合 --clarify")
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
    parser.add_argument(
        "--clarify",
        action="store_true",
        help="M2 澄清编排（检测→追问→重生成）；默认关闭以保持 M0/M1 单轮行为。"
        "M2 正式运行固定 --split dev --stage m2 --business-semantics --clarify",
    )
    parser.add_argument(
        "--max-turns",
        type=int,
        default=MAX_TURNS,
        help=f"澄清最大轮次（默认 {MAX_TURNS} = 一轮基线 + 最多一轮澄清）；仅 --clarify 时生效",
    )
    parser.add_argument(
        "--repair",
        action="store_true",
        help="M3 SQL 执行错误修复；默认关闭。修复循环与 attempts 轨迹已接入；"
        "M3 正式运行固定 --split dev --stage m3 --business-semantics --repair",
    )
    parser.add_argument(
        "--max-repairs",
        type=int,
        default=MAX_REPAIRS,
        help=f"最多修复轮数（默认 {MAX_REPAIRS}）；仅 --repair 时生效",
    )
    parser.add_argument(
        "--fast",
        type=int,
        nargs="?",
        const=40,
        default=None,
        help="两层评测第一层：在 N 条分层小切片上快跑判方向（默认 40，seed 固定可复现），"
        "确认方向后再去掉它跑全量",
    )
    parser.add_argument(
        "--max-total-tokens",
        type=int,
        default=None,
        help="运行级 token 成本上限；累计超限时记录当前题后中止并返回码 2（默认不限制）",
    )
    parser.add_argument("--json", action="store_true", help="只输出 JSON 汇总")
    parser.add_argument(
        "--env-file",
        type=Path,
        action="append",
        metavar="PATH",
        help="可信本地运行器的配置文件，可重复；后指定的文件覆盖先前的，内容不回显",
    )
    args = parser.parse_args(argv)

    if args.planning and (not args.clarify or args.stage == "v2-rag" or args.split == "test"):
        parser.error("--planning 需要 --clarify，不能与 v2-rag 或 --split test 同用")
    if args.resume and not args.run_dir:
        parser.error("--resume 需要配合 --run-dir 指定已有运行目录")
    if args.resume and args.no_save:
        parser.error("--resume 不能与 --no-save 同时使用")
    if args.max_turns < 1:
        parser.error("--max-turns 必须 >= 1")
    if args.max_repairs < 1:
        parser.error("--max-repairs 必须 >= 1")
    if args.max_total_tokens is not None and args.max_total_tokens < 1:
        parser.error("--max-total-tokens 必须 >= 1")

    if args.env_file:
        missing = [str(path) for path in args.env_file if not path.is_file()]
        if missing:
            parser.error(f"配置文件不存在：{', '.join(missing)}")
        load_env_files(args.env_file)

    settings = get_settings()
    save = settings.save_artifacts and not args.no_save
    _reject_demo_snapshot(settings.sqlmate_dsn, parser)

    created: list[Path] = []
    planning_kwargs: dict[str, Any] = {"planning": True} if args.planning else {}
    try:
        results = evaluate_file(
            args.file,
            limit=args.limit,
            split=args.split,
            stage=args.stage,
            save=save,
            run_dir=args.run_dir,
            resume=args.resume,
            business_semantics=args.business_semantics,
            clarify=args.clarify,
            max_turns=args.max_turns,
            repair=args.repair,
            max_repairs=args.max_repairs,
            fast=args.fast,
            max_total_tokens=args.max_total_tokens,
            on_run_created=created.append,
            **planning_kwargs,
        )
    except TokenBudgetExceeded as exc:
        print(f"\n{exc}", file=sys.stderr)
        for run_dir in created:
            print(f"artifacts: {run_dir}", file=sys.stderr)
        print(
            "已完成的逐题记录保留在 items.jsonl；调高 --max-total-tokens 后可用 --resume 续跑。",
            file=sys.stderr,
        )
        return 2
    summary = summarize(results)

    if args.json:
        # stdout 只输出 JSON 便于管道；产物路径走 stderr，保持 stdout 纯净
        for run_dir in created:
            print(f"artifacts: {run_dir}", file=sys.stderr)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        # 切片优先：直接看哪张切片掉了，不逐条转储失败（结尾不再需要读 155 条）
        print()
        for run_dir in created:
            print(f"artifacts: {run_dir}")
        _print_slice_summary(summary)
        failed = sum(1 for result in results if not result.ex)
        if failed:
            where = (
                f"{created[0]}/failures.md"
                if created
                else "重跑带保存查看 failures.md，或用 --json 取 summary"
            )
            print(f"失败 {failed} 条，详见 {where}；不在此逐条转储。")
    return 0


def _reject_demo_snapshot(dsn: str, parser: argparse.ArgumentParser) -> None:
    """演示裁剪库只服务公网 Demo，不得产出 dev / test 的 EX 结论。"""
    try:
        info = probe_snapshot(dsn)
    except SnapshotProbeError as exc:
        print(f"警告：无法确认数据库快照（{exc}），按全量库继续。", file=sys.stderr)
        return
    if info.demo:
        parser.error(
            f"当前数据库是演示裁剪快照（{info.snapshot_id}），不能用于评测结论；"
            "请把 SQLMATE_DSN 指回全量快照后重跑。"
        )


def _print_slice_summary(summary: dict[str, Any]) -> None:
    """非 JSON 模式：切片优先的紧凑汇总，单 run 只给噪声带阈值。"""
    total = summary.get("total", 0)
    ex_rate = summary.get("ex_rate")
    ex_pct = f"{ex_rate * 100:.2f}%" if isinstance(ex_rate, (int, float)) else "—"
    print(f"# 切片汇总（共 {total} 条，总体 EX {ex_pct}）")
    print("> 信号判定需与基线配对比较：uv run python scripts/compare_runs.py；")
    print("> 噪声带 = 3/n pp，落在带内判为噪声、不进归因会（见 docs/experiment_protocol.md）。")
    print()

    def render(title: str, blocks: dict[str, Any]) -> None:
        if not blocks:
            return
        print(f"## {title}")
        print("| 切片 | n | EX | 噪声带 |")
        print("| --- | ---: | ---: | ---: |")
        for key, block in blocks.items():
            n = block.get("total", 0)
            rate = block.get("ex_rate")
            pct = f"{rate * 100:.2f}%" if isinstance(rate, (int, float)) else "—"
            nb = block.get("noise_band_pp")
            nb_text = f"{nb:.2f}pp" if isinstance(nb, (int, float)) else "—"
            print(f"| {key} | {n} | {pct} | {nb_text} |")
        print()

    render("按难度", summary.get("by_difficulty") or {})
    render("单表/多表", summary.get("by_table_count") or {})
    render("按算子", summary.get("by_operator") or {})
    render("按歧义槽位", summary.get("by_ambiguity") or {})


if __name__ == "__main__":
    raise SystemExit(main())
