"""阶段 6.1 解释与溯源：一句话结论 + 实际使用的表 / 列。

两部分都不调用模型，保证可复现、可核对：

- 结论只读结果集的列名与行值，按固定模板压成 1~2 句，避免自由生成引入幻觉；
- 溯源解析真正执行过的 SQL，把表名与列名对到 ``execution.schema`` 白名单上，
  不在 schema 中的引用单独列出，前端据此提示「模型写出了不存在的表 / 列」。

本模块不读取用户问题、gold 或评测标注，也不改变运行内核的行为。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Sequence

import sqlglot
from sqlglot import exp

from sqlmate.execution.schema import TABLES, Table

from .charts import column_kinds, display_label

SUMMARY_MAX_SENTENCES = 2
_SELECT_TYPES = (exp.Select, exp.Union, exp.Intersect, exp.Except)
_WHITESPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class TableTrace:
    """一条 SQL 引用的一张表；``columns`` 按 SQL 中出现顺序去重。"""

    name: str
    description: str
    columns: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "columns": list(self.columns),
        }


@dataclass(frozen=True)
class SqlTrace:
    """溯源结果；``unknown`` 收集 schema 中没有的表 / 列引用。"""

    tables: tuple[TableTrace, ...]
    unknown: tuple[str, ...]
    parse_ok: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "parse_ok": self.parse_ok,
            "tables": [table.to_dict() for table in self.tables],
            "unknown": list(self.unknown),
        }


def build_summary(
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
    *,
    truncated: bool = False,
    error_code: str | None = None,
) -> str:
    """把结果集压成不超过 ``SUMMARY_MAX_SENTENCES`` 句的结论。"""
    names = list(columns)
    data = [list(row) for row in rows]

    if error_code is not None:
        return "查询未执行成功，暂无结论。"
    if not data:
        return "当前筛选条件下没有匹配的数据。"

    sentences: list[str] = []
    if len(data) == 1:
        sentences.append(_single_row_text(names, data[0]))
    else:
        sentences.append(_multi_row_text(names, data))

    if truncated:
        sentences.append("结果达到沙箱行数上限，结论仅基于已返回部分。")
    return "".join(sentences[:SUMMARY_MAX_SENTENCES])


def trace_sql(sql: str) -> SqlTrace:
    """解析 SQL，返回实际引用的表与列，并标出 schema 中不存在的引用。"""
    tree = _parse(sql)
    if tree is None:
        return SqlTrace(tables=(), unknown=(), parse_ok=False)

    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    schema = {table.name: table for table in TABLES}

    alias_to_table: dict[str, str] = {}
    ordered: list[str] = []
    unknown: list[str] = []
    for table in tree.find_all(exp.Table):
        name = (table.name or "").lower()
        if not name or name in cte_names:
            continue
        alias_to_table[(table.alias_or_name or name).lower()] = name
        alias_to_table.setdefault(name, name)
        if name not in schema:
            _append(unknown, name)
            continue
        if name not in ordered:
            ordered.append(name)

    used: dict[str, list[str]] = {name: [] for name in ordered}
    select_aliases = {
        projection.alias.lower()
        for select in tree.find_all(exp.Select)
        for projection in select.selects
        if isinstance(projection, exp.Alias) and projection.alias
    }

    for column in tree.find_all(exp.Column):
        name = (column.name or "").lower()
        if not name:
            continue
        qualifier = (column.table or "").lower()
        if qualifier:
            table_name = alias_to_table.get(qualifier, qualifier)
            if table_name in cte_names:
                continue
            table = schema.get(table_name)
            if table is None:
                _append(unknown, table_name)
                continue
            if name not in _column_names(table):
                _append(unknown, f"{table_name}.{name}")
                continue
            _append(used[table_name], name)
            continue

        if name in select_aliases:
            continue
        owners = [t for t in ordered if t in schema and name in _column_names(schema[t])]
        if not owners:
            _append(unknown, name)
        elif len(owners) == 1:
            _append(used[owners[0]], name)
        else:
            # 未标表且多张候选表都有该列：不猜归属，全部列出并保留提示。
            for table_name in owners:
                _append(used[table_name], name)

    tables = tuple(
        TableTrace(
            name=name,
            description=schema[name].description,
            columns=tuple(used[name]),
        )
        for name in ordered
        if name in schema
    )
    return SqlTrace(tables=tables, unknown=tuple(unknown), parse_ok=True)


def _parse(sql: str) -> exp.Expr | None:
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except Exception:
        return None
    return tree if isinstance(tree, _SELECT_TYPES) else None


def _column_names(table: Table) -> frozenset[str]:
    return frozenset(column.name for column in table.columns)


def _append(items: list[str], value: str) -> None:
    if value not in items:
        items.append(value)


def _single_row_text(names: list[str], row: Sequence[Any]) -> str:
    pairs = [
        f"{names[index]} = {_format_cell(row[index])}"
        for index in range(min(len(names), 4))
    ]
    suffix = " 等" if len(names) > 4 else ""
    return f"查询返回 1 行：{'，'.join(pairs)}{suffix}。"


def _multi_row_text(names: list[str], rows: list[list[Any]]) -> str:
    kinds = column_kinds(names, rows)
    numeric = [index for index, kind in enumerate(kinds) if kind == "number"]
    labels = [index for index, kind in enumerate(kinds) if kind in ("category", "temporal")]
    if not numeric:
        return f"共 {len(rows)} 行，结果中没有数值列。"

    value_index = numeric[0]
    points = [(row, row[value_index]) for row in rows if _is_number(row[value_index])]
    if not points:
        return f"共 {len(rows)} 行，{names[value_index]} 没有可比较的数值。"

    high_row, high_value = max(points, key=lambda item: item[1])
    low_row, low_value = min(points, key=lambda item: item[1])
    name = names[value_index]
    if labels:
        label_index = labels[0]
        return (
            f"共 {len(rows)} 行，{_clip(display_label(high_row[label_index]))} 的 {name} "
            f"最高（{_format_number(high_value)}），"
            f"{_clip(display_label(low_row[label_index]))} 最低（{_format_number(low_value)}）。"
        )
    return f"共 {len(rows)} 行，{name} 最高为 {_format_number(high_value)}，最低为 {_format_number(low_value)}。"


def _format_cell(value: Any) -> str:
    if _is_number(value):
        return _format_number(value)
    return _clip(display_label(value))


def _format_number(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return "—"
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        if value.is_integer():
            return f"{int(value):,}"
        return f"{value:,.2f}"
    return _clip(str(value))


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)


def _clip(text: str) -> str:
    """单行化并去掉句号，避免数据文本把结论撑成多于 2 句。"""
    collapsed = _WHITESPACE.sub(" ", str(text)).strip()
    collapsed = collapsed.replace("。", "，").rstrip("，")
    if len(collapsed) > 48:
        return collapsed[:46] + "…"
    return collapsed
