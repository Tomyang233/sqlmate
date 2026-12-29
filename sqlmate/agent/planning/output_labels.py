"""Validate explicit output labels against literal CASE branches in final projections."""

import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.scope import Scope, build_scope

OUTPUT_LABEL_MISMATCH = "output_label_mismatch"
OUTPUT_LABEL_HINT = (
    "该候选已通过 SQL 执行，但最终分类列输出了题干未指定的标签：{unexpected}。"
    "请按题干原文输出这些分类标签：{expected}。"
    "只修订最终分类列的取值及依赖这些取值的排序，保留分类条件和 WHERE 枚举值。"
)

_QUOTES = "“”‘’「」『』\"'"
_LABEL = rf"[{_QUOTES}]?[\w][\w -]{{0,23}}[{_QUOTES}]?"
_LABEL_LIST = rf"{_LABEL}(?:\s*、\s*{_LABEL}){{1,7}}"
_DECLARED_LABELS = re.compile(
    rf"(?:输出标签|分类标签|类别标签|分类值|类别值)\s*(?:分别)?(?:为|是|用|[:：])\s*({_LABEL_LIST})"
    r"(?=\s*(?:[，。？！；,!?;]|$))"
)
_ORDERED_LABELS = re.compile(rf"按\s*({_LABEL_LIST})\s*的顺序\s*(?:列出|输出|返回|展示)")
_CATEGORY_CONTEXT = re.compile(r"类别|分类|各有多少|分别有多少")


def _parse_labels(text: str) -> tuple[str, ...]:
    return tuple(label.strip().strip(_QUOTES) for label in text.split("、"))


def required_output_labels(question: str) -> tuple[str, ...]:
    """Read named categories from the question only, with an explicit output cue."""
    declared = _DECLARED_LABELS.search(question)
    if declared is not None:
        return _parse_labels(declared[1])

    # An ordering list can also name columns. Require prior value definitions.
    ordered = _ORDERED_LABELS.search(question)
    if ordered is None:
        return ()
    labels = _parse_labels(ordered[1])
    definitions = question[:ordered.start()]
    if all(
        re.search(rf"(?:为|是|记作)\s*[{_QUOTES}]?{re.escape(label)}[{_QUOTES}]?\s*(?=[，。！？；,;]|$)", definitions)
        for label in labels
    ):
        return labels
    # 分类计数题里「按 X、Y、Z 的顺序列出」本身即声明了标签原文与顺序。
    if _CATEGORY_CONTEXT.search(question) and not re.search(r"输出\s*\d*\s*列|两列|三列", question):
        return labels
    return ()


def _projected_case(scope: Scope, projection: exp.Expr) -> exp.Case | None:
    """Follow an unambiguous output column through subqueries and CTEs."""
    visited: set[int] = set()
    while id(scope) not in visited:
        visited.add(id(scope))
        expression = projection.unalias().unnest()
        if isinstance(expression, exp.Case):
            return expression
        if not isinstance(expression, exp.Column) or expression.is_star:
            return None
        sources = scope.selected_sources
        if expression.table:
            source = sources.get(expression.table)
        else:
            source = next(iter(sources.values())) if len(sources) == 1 else None
        if source is None:
            return None
        node, next_scope = source
        if not isinstance(next_scope, Scope) or not isinstance(next_scope.expression, exp.Select):
            return None
        scope = next_scope
        aliases = node.alias_column_names or next_scope.outer_columns
        selects = next_scope.expression.selects
        if any(item.is_star for item in selects):
            return None
        matches = [
            item for index, item in enumerate(selects)
            if (aliases[index] if index < len(aliases) else item.alias_or_name) == expression.name
        ]
        if len(matches) != 1:
            return None
        projection = matches[0]
    return None


def _case_values(case: exp.Case) -> set[str] | None:
    values = set()
    branches = [branch.args["true"] for branch in case.args["ifs"]]
    branches.append(case.args.get("default"))
    for branch in branches:
        if branch is None or isinstance(branch, exp.Null):
            continue
        value = branch.unnest()
        if not isinstance(value, exp.Literal) or not value.is_string:
            return None
        values.add(value.this)
    return values


def output_label_feedback(sql: str, expected: tuple[str, ...]) -> str | None:
    if not expected:
        return None
    try:
        tree = normalize_identifiers(sqlglot.parse_one(sql, read="postgres"), dialect="postgres")
        scope = build_scope(tree)
        if scope is None or not isinstance(scope.expression, exp.Select):
            return None
        cases = [
            case for item in scope.expression.selects
            if (case := _projected_case(scope, item)) is not None
        ]
        # The expected labels do not identify a column if several CASE outputs exist.
        values = _case_values(cases[0]) if len(cases) == 1 else None
    except SqlglotError:
        return None
    unexpected = values.difference(expected) if values else set()
    if unexpected:
        return OUTPUT_LABEL_HINT.format(unexpected="、".join(sorted(unexpected)), expected="、".join(expected))
    return None
