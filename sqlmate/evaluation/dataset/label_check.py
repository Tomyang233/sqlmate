"""校验 gold 样本的 `tables` / `operators` 标签是否与 gold SQL 一致。

规则与 docs/evaluation.md「标签字典 · 算子标签」对齐：
- 标签描述 gold SQL，不描述预测 SQL；
- 标签集合必须与 SQL 实际能力精确匹配（不多标、不漏标）；
- `date_trunc` 覆盖 `DATE_TRUNC`、`EXTRACT(<时间单位> FROM ...)`、`TO_CHAR` 按粒度聚合；
- `order_limit` 必须同时出现 `ORDER BY` 与 `LIMIT`；
- `null_handling` 含 `IS NULL` / `COALESCE` / `NULLIF` 或内外连接，不包含 `NULLS LAST`。

表标签：与 gold SQL 实际引用的表精确匹配（排除 CTE 别名）。
"""

from __future__ import annotations

import re
from typing import Iterable

from sqlglot import parse_one
from sqlglot import exp

# sqlglot 未在包级导出 Expression，运行时从 expressions 包可用
from sqlglot.expressions import Expression  # pyright: ignore[reportPrivateImportUsage]

# EXTRACT 可视为时间粒度化的时间单位（与 date_trunc 语义等价）
_GRANULARITY_UNITS = frozenset(
    {
        "year", "month", "day", "week", "hour", "minute", "second",
        "quarter", "dow", "isodow", "doy", "century", "millennium",
    }
)
_TIME_COLUMN = re.compile(r"(_timestamp|_date)$", re.IGNORECASE)


def infer_tables(sql: str) -> set[str]:
    """gold SQL 实际引用的表名集合（排除 CTE 别名与子查询别名）。"""
    tree = parse_one(sql, read="postgres")
    cte_aliases = {c.alias.lower() for c in tree.find_all(exp.CTE) if c.alias}
    return {
        t.name.lower()
        for t in tree.find_all(exp.Table)
        if t.name and t.name.lower() not in cte_aliases
    }


def _has_time_predicate(node: Expression) -> bool:
    """节点内是否对时间列做了比较 / 区间过滤，或用 EXTRACT 做条件。"""
    for predicate in node.find_all(exp.Binary):
        if isinstance(predicate, (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ, exp.NEQ)):
            cols = {c.name for c in predicate.find_all(exp.Column) if c.name}
            if any(_TIME_COLUMN.search(name) for name in cols):
                return True
            if predicate.find(exp.Extract) is not None:
                return True
    for between in node.find_all(exp.Between):
        cols = {c.name for c in between.find_all(exp.Column) if c.name}
        if any(_TIME_COLUMN.search(name) for name in cols):
            return True
        if between.find(exp.Extract) is not None:
            return True
    return False


def infer_operators(sql: str) -> set[str]:
    """根据 gold SQL 推断应出现的算子标签集合。"""
    tree = parse_one(sql, read="postgres")
    operators: set[str] = set()

    if tree.find(exp.Count) is not None:
        operators.add("count")
    if tree.find(exp.Sum) is not None:
        operators.add("sum")
    if tree.find(exp.Avg) is not None:
        operators.add("avg")
    if tree.find(exp.Min) is not None:
        operators.add("min")
    if tree.find(exp.Max) is not None:
        operators.add("max")
    if tree.find(exp.Group) is not None:
        operators.add("group_by")
    if tree.find(exp.Having) is not None:
        operators.add("having")
    if any(tree.find_all(exp.Join)):
        operators.add("join")
    if tree.find(exp.Distinct) is not None:
        operators.add("distinct")
    if tree.find(exp.Case) is not None:
        operators.add("case_when")

    if (
        tree.find(exp.DateTrunc) is not None
        or tree.find(exp.TimestampTrunc) is not None
        or tree.find(exp.ToChar) is not None
        or tree.find(exp.TimeToStr) is not None
    ):
        operators.add("date_trunc")
    for extract in tree.find_all(exp.Extract):
        field = extract.name.lower() if extract.name else ""
        if field in _GRANULARITY_UNITS:
            operators.add("date_trunc")
            break

    if tree.find(exp.Order) is not None and tree.find(exp.Limit) is not None:
        operators.add("order_limit")

    if len(list(tree.find_all(exp.Select))) > 1:
        operators.add("subquery")

    if (
        tree.find(exp.Coalesce) is not None
        or tree.find(exp.Nullif) is not None
        or tree.find(exp.Is) is not None
        or any(j.side in ("LEFT", "RIGHT", "FULL") for j in tree.find_all(exp.Join))
    ):
        operators.add("null_handling")

    for clause in (*tree.find_all(exp.Where), *tree.find_all(exp.Having)):
        if _has_time_predicate(clause):
            operators.add("time_filter")
            break

    return operators


def check_labels(sample_id: str, gold_sql: str, tables: Iterable[str], operators: Iterable[str]) -> list[str]:
    """返回标签不一致的问题描述；空列表表示通过。"""
    issues: list[str] = []

    try:
        actual_tables = infer_tables(gold_sql)
        actual_operators = infer_operators(gold_sql)
    except Exception as exc:  # noqa: BLE001 — 解析失败应作为标签问题上报
        issues.append(f"{sample_id}: gold_sql 解析失败，无法校验标签: {exc}")
        return issues

    labeled_tables = {t.lower() for t in tables}
    missing_tables = sorted(actual_tables - labeled_tables)
    extra_tables = sorted(labeled_tables - actual_tables)
    if missing_tables:
        issues.append(f"{sample_id}: tables 漏标 {missing_tables}")
    if extra_tables:
        issues.append(f"{sample_id}: tables 多标 {extra_tables}")

    labeled_operators = set(operators)
    missing_ops = sorted(actual_operators - labeled_operators)
    extra_ops = sorted(labeled_operators - actual_operators)
    if missing_ops:
        issues.append(f"{sample_id}: operators 漏标 {missing_ops}")
    if extra_ops:
        issues.append(f"{sample_id}: operators 多标 {extra_ops}")

    return issues
