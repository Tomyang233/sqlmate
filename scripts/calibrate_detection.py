"""M2 盲检测离线校准：dev ambiguous / clear 上的检测率、误追问率与成本。

用法：
    PYTHONPATH=. uv run python scripts/calibrate_detection.py --limit 5   # 小样本冒烟
    PYTHONPATH=. uv run python scripts/calibrate_detection.py             # dev 全量（118 条）

只读问题与 category 做分层统计，不读取 ``ambiguity`` 标注；test 样本会被拒绝。
输出默认写入 ``artifacts/detection/{timestamp}_dev/summary.json``。
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlmate.agent.clarify.protocol import clarification_protocol_hash
from sqlmate.agent.clarify.detect import DETECTION_VERSION, detect_ambiguity
from sqlmate.evaluation.dataset.dataset import load_samples
from sqlmate.settings import PROJECT_ROOT, get_settings

DEFAULT_FILE = PROJECT_ROOT / "data" / "eval" / "gold.json"
DEFAULT_CATEGORIES = ("ambiguous", "clear")


def _parse_categories(value: str) -> tuple[str, ...]:
    categories = tuple(part.strip() for part in value.split(",") if part.strip())
    unknown = sorted(set(categories) - set(DEFAULT_CATEGORIES))
    if unknown:
        raise argparse.ArgumentTypeError(f"只支持 {DEFAULT_CATEGORIES}，收到 {unknown}")
    return categories


def _bucket() -> dict[str, Any]:
    return {
        "total": 0,
        "detected": 0,
        "calls": 0,
        "latency_s": 0.0,
        "tokens": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
    }


def _add_tokens(total: dict[str, int], tokens: dict[str, int]) -> None:
    for key in total:
        total[key] += int(tokens.get(key) or 0)


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="M2 盲检测离线校准")
    parser.add_argument("--file", default=str(DEFAULT_FILE), help="gold 样本 JSON 路径")
    parser.add_argument("--limit", type=int, default=None, help="只跑前 N 条（过滤后截断）")
    parser.add_argument(
        "--categories",
        type=_parse_categories,
        default=DEFAULT_CATEGORIES,
        help="参与校准的类别，逗号分隔；默认 ambiguous,clear",
    )
    parser.add_argument(
        "--business-semantics",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="候选生成是否注入业务口径；默认开启以对齐 A1.1",
    )
    parser.add_argument("--output", default=None, help="summary.json 路径")
    parser.add_argument(
        "--max-total-tokens",
        type=int,
        default=None,
        help="检测调用累计 token 上限；超限停止并保留已处理样本（默认不限制）",
    )
    args = parser.parse_args(argv)

    samples = load_samples(args.file)
    if any(sample.split == "test" for sample in samples):
        # 封存约束：即使只抽类别，也不允许脚本接触 test
        samples = [sample for sample in samples if sample.split != "test"]
    selected = [
        sample
        for sample in samples
        if sample.split == "dev" and sample.category in args.categories
    ]
    if args.limit is not None:
        selected = selected[: args.limit]
    if not selected:
        raise SystemExit("没有符合条件的 dev 样本")

    started = time.perf_counter()
    buckets = {category: _bucket() for category in args.categories}
    slot_counts: Counter[str] = Counter()
    pair_counts: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    items: list[dict[str, Any]] = []
    spent_tokens = 0
    budget_exceeded = False

    for index, sample in enumerate(selected, start=1):
        identity = sample.customer_unique_id if sample.scope == "customer" else None
        detection = detect_ambiguity(
            sample.question,
            business_semantics=args.business_semantics,
            customer_unique_id=identity,
        )
        bucket = buckets[sample.category]
        bucket["total"] += 1
        bucket["detected"] += int(detection.divergent)
        bucket["calls"] += detection.calls
        bucket["latency_s"] += detection.latency_s
        _add_tokens(bucket["tokens"], detection.tokens)

        reasons[detection.reason] += 1
        if detection.divergent and detection.slot is not None:
            slot_counts[detection.slot] += 1
        for pair in detection.divergent_pairs:
            pair_counts[f"{pair.left}|{pair.right}"] += 1

        items.append(
            {
                "id": sample.id,
                "category": sample.category,
                "divergent": detection.divergent,
                "slot": detection.slot,
                "reason": detection.reason,
                "divergent_pairs": [f"{pair.left}|{pair.right}" for pair in detection.divergent_pairs],
                "calls": detection.calls,
                "latency_s": round(detection.latency_s, 3),
                "tokens": detection.tokens,
            }
        )
        mark = "ASK" if detection.divergent else "SKIP"
        print(
            f"[{index}/{len(selected)}] {sample.id} {mark} "
            f"slot={detection.slot} reason={detection.reason}"
        )
        spent_tokens += int(detection.tokens.get("total_tokens") or 0)
        if args.max_total_tokens is not None and spent_tokens > args.max_total_tokens:
            budget_exceeded = True
            print(
                f"\n检测成本超限：已用 {spent_tokens} > 上限 {args.max_total_tokens}，"
                f"保留已处理的 {index} 条样本。"
            )
            break

    for bucket in buckets.values():
        bucket["avg_calls"] = round(bucket["calls"] / bucket["total"], 3) if bucket["total"] else 0.0
        bucket["avg_latency_s"] = (
            round(bucket["latency_s"] / bucket["total"], 3) if bucket["total"] else 0.0
        )
        bucket["latency_s"] = round(bucket["latency_s"], 3)

    ambiguous = buckets.get("ambiguous")
    clear = buckets.get("clear")
    summary: dict[str, Any] = {
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "split": "dev",
        "categories": list(args.categories),
        "detection_version": DETECTION_VERSION,
        "clarification_protocol_hash": clarification_protocol_hash(),
        "business_semantics": args.business_semantics,
        "models": {
            "classifier": settings.model_for("fast"),
            "sql": settings.model_for("sql"),
        },
        "generation": {"temperature": 0.0, "seed": settings.llm_seed},
        "detection_rate": (
            round(ambiguous["detected"] / ambiguous["total"], 4)
            if ambiguous and ambiguous["total"]
            else None
        ),
        "false_clarification_rate": (
            round(clear["detected"] / clear["total"], 4)
            if clear and clear["total"]
            else None
        ),
        "by_category": buckets,
        "divergent_slots": dict(sorted(slot_counts.items())),
        "divergent_pairs": dict(sorted(pair_counts.items())),
        "reasons": dict(sorted(reasons.items())),
        "budget": {
            "max_total_tokens": args.max_total_tokens,
            "spent_tokens": spent_tokens,
            "exceeded": budget_exceeded,
        },
        "elapsed_s": round(time.perf_counter() - started, 3),
        "items": items,
    }

    output = (
        Path(args.output)
        if args.output
        else PROJECT_ROOT
        / "artifacts"
        / "detection"
        / f"{datetime.now().strftime('%Y%m%dT%H%M%S')}_dev"
        / "summary.json"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nsummary: {output}")
    print(
        json.dumps(
            {
                "detection_rate": summary["detection_rate"],
                "false_clarification_rate": summary["false_clarification_rate"],
                "by_category": summary["by_category"],
                "divergent_slots": summary["divergent_slots"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 2 if budget_exceeded else 0


if __name__ == "__main__":
    raise SystemExit(main())
