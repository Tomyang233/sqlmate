"""Classify undefined-column feedback from the candidate and the static schema."""

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.scope import Scope, traverse_scope

from sqlmate.execution.schema import TABLES

_TABLE_COLUMNS = {table.name: {column.name for column in table.columns} for table in TABLES}

COLUMN_NOT_FOUND_HINTS = {
    "qualified_column": (
        "限定列引用的表别名下没有该列。根据 schema 和当前 FROM/JOIN 绑定核对列的归属，"
        "使用实际包含该列的表及其别名，保留原业务口径、过滤和输出列。"
    ),
    "order_alias": (
        "检查 ORDER BY 表达式的作用域：同层 SELECT 的输出别名可单独排序，"
        "不能用在 ORDER BY 的 CASE 等表达式内部。将投影放入子查询或 CTE，"
        "在外层用其输入列计算排序表达式。保留原业务口径和输出列。"
        "修复排序时同时检查结果中的分类值是否与题干标签原文一致，并按题干指定的顺序输出。"
        "如上一候选擅自翻译或改写了分类值，请恢复题干标签原文；用户明确要求翻译或映射时按其要求。"
    ),
    "unclassified": (
        "检查候选中的列名拼写、表别名绑定以及当前查询层可见的输入列，"
        "包括子查询和 CTE 实际输出的列。保留原业务口径和输出列。"
    ),
}


def _input_columns(scope: Scope) -> dict[str, set[str] | None]:
    columns: dict[str, set[str] | None] = {}
    for alias, (node, source) in scope.selected_sources.items():
        # A source can rename its columns or shadow a physical table with a CTE.
        if (
            isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier)
            and not source.catalog and source.db in {"", "public"}
            and not node.alias_column_names
        ):
            columns[alias] = _TABLE_COLUMNS.get(source.name)
        else:
            columns[alias] = None
    return columns


def _order_alias_in_expression(scope: Scope, columns: dict[str, set[str] | None]) -> exp.Column | None:
    select = scope.expression
    order = select.args.get("order")
    if order is None or scope.can_be_correlated or any(names is None for names in columns.values()):
        return None

    input_names = {name for names in columns.values() if names is not None for name in names}
    output_only = {item.alias for item in select.expressions if isinstance(item, exp.Alias)} - input_names
    for item in order.expressions:
        expression = item.this.unnest()
        if isinstance(expression, exp.Column):
            continue
        for column in expression.find_all(exp.Column):
            if not column.table and column.name in output_only and column.find_ancestor(exp.Select) is select:
                return column
    return None


def column_not_found_feedback(sql: str) -> tuple[str, str]:
    """Return a stable category and a repair hint without database diagnostics."""
    order_alias = None
    try:
        tree = normalize_identifiers(sqlglot.parse_one(sql, read="postgres"), dialect="postgres")
        for scope in traverse_scope(tree):
            if not isinstance(scope.expression, exp.Select):
                continue
            columns = _input_columns(scope)
            for column in scope.find_all(exp.Column):
                names = columns.get(column.table)
                if names is not None and not column.is_star and column.name not in names:
                    reference = column.sql(dialect="postgres", comments=False)
                    return "qualified_column", COLUMN_NOT_FOUND_HINTS["qualified_column"] + f" 检查 {reference}。"
            if order_alias is None:
                order_alias = _order_alias_in_expression(scope, columns)
    except SqlglotError:
        order_alias = None
    if order_alias is not None:
        reference = order_alias.sql(dialect="postgres", comments=False)
        return "order_alias", COLUMN_NOT_FOUND_HINTS["order_alias"] + f" 检查输出别名 {reference}。"
    return "unclassified", COLUMN_NOT_FOUND_HINTS["unclassified"]
