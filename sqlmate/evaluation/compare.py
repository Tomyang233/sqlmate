"""执行准确率（EX）结果集比较器。

比较两条 SQL 的结果集是否等价：
- 忽略列顺序、列别名、行顺序；
- 浮点数四舍五入到 6 位小数后比较；
- NULL 与 NULL 视为相等；
- 重复行按多重集比较（行出现次数必须一致）。
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from itertools import permutations
from numbers import Number
from typing import Any, Sequence, SupportsFloat, SupportsIndex

_MAX_PERMUTATION_COLUMNS = 6
_FLOAT_DIGITS = 6


@dataclass(frozen=True)
class CompareResult:
    equal: bool
    reason: str = ""


def _is_null(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    return False


def _canonical_value(value: Any) -> tuple[str, Any]:
    """把值转成可哈希、带类型标记的形式。"""
    if _is_null(value):
        return ("null", None)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, Number):
        assert isinstance(value, (SupportsFloat, SupportsIndex))
        return ("num", round(float(value), _FLOAT_DIGITS))
    if isinstance(value, (datetime, date)):
        return ("datetime", value.isoformat())
    if isinstance(value, (bytes, bytearray)):
        return ("bytes", bytes(value))
    return ("text", str(value))


def _canonical_rows(rows: Sequence[Sequence[Any]]) -> list[tuple[tuple[str, Any], ...]]:
    return [tuple(_canonical_value(v) for v in row) for row in rows]


def _column_orders(
    gold_columns: Sequence[str], pred_columns: Sequence[str]
) -> list[tuple[int, ...]]:
    """生成候选的列对齐顺序。"""
    n = len(gold_columns)
    gold_names = [str(c) for c in gold_columns]
    pred_names = [str(c) for c in pred_columns]

    # 列名完全一致且无重复：按名字对齐，只需一种顺序
    if len(set(gold_names)) == n and len(set(pred_names)) == n and set(gold_names) == set(pred_names):
        index = {name: i for i, name in enumerate(pred_names)}
        return [tuple(index[name] for name in gold_names)]

    # 列名不同（别名不同）：穷举列顺序，列数过多时退化为按原顺序
    if n <= _MAX_PERMUTATION_COLUMNS:
        return list(permutations(range(n)))
    return [tuple(range(n))]


def compare_result_sets(
    gold_columns: Sequence[str],
    gold_rows: Sequence[Sequence[Any]],
    pred_columns: Sequence[str],
    pred_rows: Sequence[Sequence[Any]],
) -> CompareResult:
    """比较 gold 与 pred 的结果集是否等价。"""
    if len(gold_columns) != len(pred_columns):
        return CompareResult(
            False, f"列数不同: gold={len(gold_columns)}, pred={len(pred_columns)}"
        )

    gold_counter = Counter(_canonical_rows(gold_rows))
    pred_canonical = _canonical_rows(pred_rows)

    for order in _column_orders(list(gold_columns), list(pred_columns)):
        reordered = Counter(tuple(row[i] for i in order) for row in pred_canonical)
        if reordered == gold_counter:
            return CompareResult(True)

    if len(gold_rows) != len(pred_rows):
        return CompareResult(
            False, f"行数不同: gold={len(gold_rows)}, pred={len(pred_rows)}"
        )
    return CompareResult(False, "结果集内容不一致")
