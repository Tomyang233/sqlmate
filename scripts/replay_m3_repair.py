#!/usr/bin/env python3
"""M3 失败回放：从 A1.1 基线抽取首轮执行失败样本，直接回放修复链。

用法：
    uv run python scripts/replay_m3_repair.py
    uv run python scripts/replay_m3_repair.py --baseline <run_dir> --max-repairs 2

设计（见 docs/plans/stage-5-repair.md 5.1）：
- 从基线 items.jsonl 抽取首轮 execution_ok=false 的样本（A1.1 预期 5 条）；
- 强制首轮生成返回已知失败 SQL，让沙箱复现原错误后进入修复循环；
- 修复轮走真实模型与沙箱，产出与正式 run 同构的 repair 轨迹；
- 产物落 artifacts/m3/，不写入 artifacts/runs/ 正式索引，不当作 dev 140 EX。
"""
from __future__ import annotations

import sys
from pathlib import Path

# 脚本直跑时 sys.path[0] 是 scripts/，需把项目根加入才能 import sqlmate
# （环境未将 sqlmate 安装到 site-packages，与仓库内其他脚本一致）。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import json
from datetime import datetime
from typing import Any, Callable

from sqlmate.agent.generate import Generation
from sqlmate.evaluation import single_case
from sqlmate.evaluation.dataset.dataset import load_samples
from sqlmate.evaluation.records import to_record
from sqlmate.evaluation.summary import summarize
from sqlmate.llm import create_chat_model
from sqlmate.settings import get_settings

DEFAULT_BASELINE = (
    "artifacts/runs/20261209T171704_m1_dev140_deepseek-v4-flash-0731-w8a8_6873fa"
)
EXPECTED_FAILURES = 5


def _first_round_exec_failures(baseline_dir: Path) -> list[dict[str, Any]]:
    records = [json.loads(line) for line in open(baseline_dir / "items.jsonl")]
    failures: list[dict[str, Any]] = []
    for record in records:
        attempts = record.get("attempts") or []
        if not attempts or attempts[0].get("execution_ok"):
            continue
        first = attempts[0]
        failures.append(
            {
                "id": record["sample"]["id"],
                "category": record["sample"].get("category"),
                "failed_sql": first.get("sql"),
                "baseline_error_code": first.get("error_code"),
                "baseline_error_message": first.get("error_message"),
            }
        )
    return failures


def _force_first_generation(
    failed_sql: str, real_generate: Callable[..., Generation]
) -> Callable[..., Generation]:
    """首轮返回已知失败 SQL；之后调用走真实生成（修复轮不受影响）。"""
    state = {"used": False}

    def wrapper(
        question: str,
        model: Any | None = None,
        customer_unique_id: str | None = None,
        business_semantics: bool = False,
    ) -> Generation:
        if not state["used"]:
            state["used"] = True
            return Generation(sql=failed_sql, raw=failed_sql, latency_s=0.0, tokens=None)
        return real_generate(
            question, model, customer_unique_id, business_semantics=business_semantics
        )

    return wrapper


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="M3 失败回放")
    parser.add_argument("--baseline", default=DEFAULT_BASELINE, help="A1.1 基线 run 目录")
    parser.add_argument("--gold", default="data/eval/gold.json")
    parser.add_argument("--max-repairs", type=int, default=2)
    parser.add_argument("--out", default=None, help="输出 JSON 路径（默认 artifacts/m3/replay_<ts>.json）")
    args = parser.parse_args(argv)

    if args.max_repairs < 1:
        parser.error("--max-repairs 必须 >= 1")

    baseline_dir = Path(args.baseline)
    failures = _first_round_exec_failures(baseline_dir)
    if len(failures) != EXPECTED_FAILURES:
        print(
            f"警告：基线首轮执行失败 {len(failures)} 条，预期 {EXPECTED_FAILURES} 条",
            file=sys.stderr,
        )

    samples = {s.id: s for s in load_samples(args.gold) if s.split == "dev"}
    missing = [f["id"] for f in failures if f["id"] not in samples]
    if missing:
        print(f"警告：以下基线样本不在 dev 集，将跳过：{missing}", file=sys.stderr)

    settings = get_settings()
    model = create_chat_model(
        streaming=False, enable_thinking=settings.llm_enable_thinking
    )
    real_generate = single_case.generate_sql

    results = []
    records_out = []
    case_rows = []
    for failure in failures:
        sample = samples.get(failure["id"])
        if sample is None:
            continue
        single_case.generate_sql = _force_first_generation(
            failure["failed_sql"], real_generate
        )
        try:
            item = single_case.evaluate_one(
                sample,
                {},
                model=model,
                repair=True,
                max_repairs=args.max_repairs,
                business_semantics=True,
            )
        finally:
            single_case.generate_sql = real_generate

        results.append(item)
        records_out.append(to_record(1, sample, item))
        meta = item.repair or {}
        attempts = item.attempts or []
        reproduced_error = attempts[0].get("error_code") if attempts else None
        case_rows.append(
            {
                "id": item.id,
                "category": item.category,
                "baseline_error": failure["baseline_error_code"],
                "reproduced_error": reproduced_error,
                "stop_reason": meta.get("stop_reason"),
                "repair_count": meta.get("repair_count"),
                "recovered": meta.get("recovered"),
                "ex": item.ex,
                "final_turn": item.final_turn,
            }
        )
        print(
            f"[{len(case_rows)}/{len(failures)}] {item.id} "
            f"stop={meta.get('stop_reason')} ex={item.ex} "
            f"recovered={meta.get('recovered')}"
        )

    summary = summarize(results)
    timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    out_path = (
        Path(args.out)
        if args.out
        else Path("artifacts") / "m3" / f"replay_{timestamp}.json"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "kind": "m3_replay",
        "generated_at": timestamp,
        "baseline_run": str(baseline_dir),
        "model": {
            "name": settings.llm_model,
            "seed": settings.llm_seed,
            "temperature": settings.llm_temperature,
        },
        "business_semantics": True,
        "max_repairs": args.max_repairs,
        "note": "失败回放，不写入 runs 索引，不当作 dev 140 EX",
        "cases": case_rows,
        "items": records_out,
        "summary": summary,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")

    repair = summary.get("repair") or {}
    print()
    print(f"# M3 失败回放（{len(case_rows)} 条）")
    print(f"产物：{out_path}")
    print(
        f"触发 {repair.get('triggered')} / 恢复 {repair.get('recovered')} / "
        f"EX 修复 {repair.get('ex_repaired')} / 退化 {repair.get('regressed')}"
    )
    print("| id | 首轮错误 | 停止原因 | 修复轮数 | 终态 EX | 恢复 |")
    print("| --- | --- | --- | ---: | ---: | ---: |")
    for row in case_rows:
        print(
            f"| {row['id']} | {row['reproduced_error']} | {row['stop_reason']} | "
            f"{row['repair_count']} | {row['ex']} | {row['recovered']} |"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
