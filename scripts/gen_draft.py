"""生成评测集补题草稿骨架。

把「不需要人填、且在人填之前就能确定」的字段预填好，输出
`data/eval/draft.json`，人只需逐条填写 question / gold_sql / semantics
（ambiguous 补 user_intent 与 candidate_sqls，edge 确认陷阱）。

预填字段：id、category、difficulty、scope=global、split 留空、
edge 的 expected_error、ambiguous 的 ambiguity.slot。
配额来自 docs/coverage.md §2 / §7 / §8 / §9；改配额需同步更新这里。

运行：
    uv run python scripts/gen_draft.py
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
GOLD_PATH = ROOT / "data" / "eval" / "gold.json"
DRAFT_PATH = ROOT / "data" / "eval" / "draft.json"

# ---- 配额配置（来源：docs/coverage.md）----
# 每个批次：(批次名, simple 数, medium 数, hard 数)
CLEAR_BATCHES = [
    ("clear_a", 12, 13, 3),
    ("clear_b", 12, 12, 4),
    ("clear_c", 9, 12, 6),
    ("clear_d", 9, 11, 7),
]

# ambiguous 每批：(批次名, simple, medium, hard, slot 列表)
# slot 配额来自 coverage §7：time_range 4 / time_granularity 3 / time_field 4 /
# sales_amount 5 / amount_basis 5 / sales_volume 4 / aggregation_grain 3 /
# customer_grain 3 / positive_review_definition 2 / order_status_scope 4 / null_policy 3
AMBIGUOUS_BATCHES = [
    (
        "ambiguous_a",
        4,
        10,
        6,
        ["time_range"] * 4
        + ["time_granularity"] * 3
        + ["time_field"] * 4
        + ["sales_amount"] * 5
        + ["amount_basis"] * 4,
    ),
    (
        "ambiguous_b",
        3,
        10,
        7,
        ["amount_basis"] * 1
        + ["sales_volume"] * 4
        + ["aggregation_grain"] * 3
        + ["customer_grain"] * 3
        + ["positive_review_definition"] * 2
        + ["order_status_scope"] * 4
        + ["null_policy"] * 3,
    ),
]

# edge 错误码配额来自 coverage §8，按顺序展开后前 10 归 a 批、后 10 归 b 批
EDGE_ERROR_CODES = (
    ["column_not_found"] * 2
    + ["table_not_allowed"] * 4
    + ["syntax_error"] * 3
    + ["undefined_function"] * 4
    + ["grouping_error"] * 3
    + ["ambiguous_column"] * 2
    + ["cardinality_violation"] * 1
    + ["type_mismatch"] * 1
)
# (批次名, simple, medium, hard, 该批错误码列表)
EDGE_BATCHES = [
    ("edge_a", 4, 4, 2, EDGE_ERROR_CODES[:10]),
    ("edge_b", 3, 4, 3, EDGE_ERROR_CODES[10:]),
]


def _existing_max_seq(gold: list[dict[str, Any]], category: str) -> int:
    """现有样本中该类别的最大序号（id 形如 clear_010 → 10）。"""
    prefix = f"{category}_"
    seqs = []
    for item in gold:
        sid = str(item.get("id", ""))
        if sid.startswith(prefix):
            tail = sid[len(prefix) :]
            if tail.isdigit():
                seqs.append(int(tail))
    return max(seqs) if seqs else 0


def _difficulty_seq(simple: int, medium: int, hard: int) -> list[str]:
    return ["simple"] * simple + ["medium"] * medium + ["hard"] * hard


def _base_sample(category: str, seq: int, difficulty: str) -> dict[str, Any]:
    return {
        "id": f"{category}_{seq:03d}",
        "category": category,
        "difficulty": difficulty,
        "scope": "global",
        "split": None,  # 切分脚本最后填
        "question": "",  # 人填
        "gold_sql": "",  # 人填
        "tables": [],  # 人填（或后续脚本从 gold 抽）
        "operators": [],  # 人填
        "semantics": [],  # 人填，必含 row_grain
        "notes": "",
    }


def build_clear(seq: int) -> tuple[list[dict[str, Any]], int]:
    samples = []
    for _name, s, m, h in CLEAR_BATCHES:
        for diff in _difficulty_seq(s, m, h):
            seq += 1
            samples.append(_base_sample("clear", seq, diff))
    return samples, seq


def build_ambiguous(seq: int) -> tuple[list[dict[str, Any]], int]:
    samples = []
    for _name, s, m, h, slots in AMBIGUOUS_BATCHES:
        diffs = _difficulty_seq(s, m, h)
        assert len(diffs) == len(slots), "ambiguous 批次难度数与 slot 数不一致"
        for diff, slot in zip(diffs, slots):
            seq += 1
            item = _base_sample("ambiguous", seq, diff)
            item["ambiguity"] = {
                "slot": slot,
                "user_intent": "",  # 人填：gold 选中的解释
                "candidate_sqls": [],  # 人填：≥2 条，gold 必须在内且结果有分歧
            }
            samples.append(item)
    return samples, seq


def build_edge(seq: int) -> tuple[list[dict[str, Any]], int]:
    samples = []
    for _name, s, m, h, codes in EDGE_BATCHES:
        diffs = _difficulty_seq(s, m, h)
        assert len(diffs) == len(codes), "edge 批次难度数与错误码数不一致"
        for diff, code in zip(diffs, codes):
            seq += 1
            item = _base_sample("edge", seq, diff)
            item["expected_error"] = code  # 预分配，人确认陷阱成立
            samples.append(item)
    return samples, seq


def main() -> int:
    gold = json.loads(GOLD_PATH.read_text(encoding="utf-8"))

    clear_seq = _existing_max_seq(gold, "clear")
    amb_seq = _existing_max_seq(gold, "ambiguous")
    edge_seq = _existing_max_seq(gold, "edge")

    clear_samples, clear_seq = build_clear(clear_seq)
    amb_samples, amb_seq = build_ambiguous(amb_seq)
    edge_samples, edge_seq = build_edge(edge_seq)

    draft = clear_samples + amb_samples + edge_samples

    DRAFT_PATH.write_text(
        json.dumps(draft, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    # 统计
    by_cat: Counter[str] = Counter()
    by_diff: Counter[str] = Counter()
    slot_counter: Counter[str] = Counter()
    err_counter: Counter[str] = Counter()
    for item in draft:
        by_cat[item["category"]] += 1
        by_diff[item["difficulty"]] += 1
        if "ambiguity" in item:
            slot_counter[item["ambiguity"]["slot"]] += 1
        if "expected_error" in item:
            err_counter[item["expected_error"]] += 1

    print(f"已生成 {len(draft)} 条草稿 → {DRAFT_PATH}")
    print(f"现有 gold：clear 最大 {_existing_max_seq(gold, 'clear')}、"
          f"ambiguous 最大 {_existing_max_seq(gold, 'ambiguous')}、"
          f"edge 最大 {_existing_max_seq(gold, 'edge')}")
    print(f"按类别：{dict(by_cat)}")
    print(f"按难度：{dict(by_diff)}")
    if slot_counter:
        print(f"ambiguous slot：{dict(slot_counter)}")
    if err_counter:
        print(f"edge expected_error：{dict(err_counter)}")
    print("\n待填字段：question / gold_sql / semantics（必含 row_grain）；"
          "ambiguous 另填 user_intent + candidate_sqls；edge 确认陷阱成立。")
    print("填完一批后并入 gold.json，再跑："
          "uv run python -m sqlmate.evaluation.dataset.validate --file data/eval/gold.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
