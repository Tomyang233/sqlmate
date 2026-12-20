"""按 (category, difficulty) 分层切分 dev / test。

规则：
- 现有 30 条（clear / ambiguous / edge 各 001~010）固定 dev，不参与切分；
- 其余样本按 (category, difficulty) 分层，用最大余数法分配 test 配额；
- 每层内按 id 排序后用固定 seed 洗牌，取前 k 条进 test；
- 写回 split 字段，并校验每层 test / dev 均至少 1 条。

运行：
    uv run python scripts/split_eval.py --file data/eval/gold.json
    uv run python scripts/split_eval.py --dry-run
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

CATEGORIES = ("clear", "ambiguous", "edge")
PINNED_DEV_IDS = {f"{cat}_{n:03d}" for cat in CATEGORIES for n in range(1, 11)}
DEFAULT_TEST_SIZE = 67
DEFAULT_SEED = 42


def allocate(test_size: int, counts: dict[tuple[str, str], int], total: int) -> dict[tuple[str, str], int]:
    """最大余数法：先取整，再按小数部分从大到小补足余数。"""
    exact = {key: test_size * n / total for key, n in counts.items()}
    alloc = {key: math.floor(value) for key, value in exact.items()}
    remainder = test_size - sum(alloc.values())
    ranked = sorted(
        counts,
        key=lambda key: (-(exact[key] - math.floor(exact[key])), key),
    )
    for key in ranked[:remainder]:
        alloc[key] += 1
    return alloc


def split_samples(
    samples: list[dict[str, Any]],
    test_size: int = DEFAULT_TEST_SIZE,
    seed: int = DEFAULT_SEED,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    pool = [item for item in samples if item["id"] not in PINNED_DEV_IDS]
    strata: dict[tuple[str, str], list[str]] = defaultdict(list)
    for item in pool:
        strata[(item["category"], item["difficulty"])].append(item["id"])

    too_small = {key: len(ids) for key, ids in strata.items() if len(ids) < 2}
    if too_small:
        raise SystemExit(f"分层样本不足 2 条，无法切分：{too_small}")

    counts = {key: len(ids) for key, ids in strata.items()}
    alloc = allocate(test_size, counts, len(pool))

    rng = random.Random(seed)
    test_ids: set[str] = set()
    for key in sorted(strata):
        ids = sorted(strata[key])
        rng.shuffle(ids)
        test_ids.update(ids[: alloc[key]])

    assigned: list[dict[str, Any]] = []
    for item in samples:
        if item["id"] in PINNED_DEV_IDS:
            split = "dev"
        else:
            split = "test" if item["id"] in test_ids else "dev"
        assigned.append({**item, "split": split})

    summary: dict[str, Any] = {
        "total": len(samples),
        "test": sum(1 for item in assigned if item["split"] == "test"),
        "dev": sum(1 for item in assigned if item["split"] == "dev"),
        "strata": {
            key: {
                "total": counts[key],
                "test": alloc[key],
                "dev": counts[key] - alloc[key],
            }
            for key in sorted(counts)
        },
    }

    for key, row in summary["strata"].items():
        if row["test"] < 1 or row["dev"] < 1:
            raise SystemExit(f"分层 {key} 切分后不足 1 条：{row}")
    if summary["test"] != test_size:
        raise SystemExit(f"test 数量 {summary['test']} 与目标 {test_size} 不一致")
    return assigned, summary


def test_seal(samples: list[dict[str, Any]]) -> str:
    """test 子集的内容摘要，用于封存校验。"""
    payload = [
        {k: item[k] for k in ("id", "question", "gold_sql", "category", "difficulty")}
        for item in sorted(samples, key=lambda x: x["id"])
        if item["split"] == "test"
    ]
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description="按 (category, difficulty) 分层切分 dev / test")
    parser.add_argument(
        "--file",
        default="data/eval/dev.json",
        help="切分前的合并集；公开仓库已切分，仅在新增样本重新切分时指定",
    )
    parser.add_argument("--test-size", type=int, default=DEFAULT_TEST_SIZE)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--dry-run", action="store_true", help="只打印结果，不写回文件")
    args = parser.parse_args()

    path = Path(args.file)
    samples = json.loads(path.read_text(encoding="utf-8"))
    assigned, summary = split_samples(samples, test_size=args.test_size, seed=args.seed)

    print(f"总量 {summary['total']}：dev {summary['dev']} / test {summary['test']}（seed={args.seed}）")
    print(f"{'分层':<22}{'总量':>6}{'test':>6}{'dev':>6}")
    for (category, difficulty), row in summary["strata"].items():
        print(f"{category + '/' + difficulty:<22}{row['total']:>6}{row['test']:>6}{row['dev']:>6}")
    print("类别分布:", dict(Counter(item["category"] for item in assigned if item["split"] == "test")), "(test)")
    print("test seal sha256:", test_seal(assigned))

    if args.dry_run:
        return
    path.write_text(json.dumps(assigned, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已写回 {path}")


if __name__ == "__main__":
    main()
