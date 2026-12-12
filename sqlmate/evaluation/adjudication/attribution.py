"""语义错误归因：执行成功但结果不一致时，用确定性规则给出主标签。

设计见 `docs/evaluation.md` 与 `docs/decisions.md`（D10）：

- 只处理执行成功且 EX=false 的样本，执行错误沿用沙箱错误码；
- 每题只记一个主标签，按固定优先级取第一个命中项，保证分布可求和；
- 只做静态 SQL 结构分析，不调用 LLM、不连接数据库（候选 SQL 结果比较由调用方注入）；
- 无法可靠判断时返回 `unknown_semantic`，不猜测。

标签枚举与优先级以本模块为唯一来源。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

import sqlglot
from sqlglot import exp

from ...execution.sandbox import SandboxResult
from .compare import compare_result_sets
from ..dataset.dataset import EvalSample

# 主标签优先级：从上游结构根因到表面症状
LABELS = (
    "ambiguous_intent",
    "wrong_table",
    "wrong_join_path",
    "wrong_time_basis",
    "wrong_aggregation_grain",
    "wrong_filter",
    "wrong_column",
    "wrong_result_shape",
)
UNKNOWN_LABEL = "unknown_semantic"

_AGGREGATES: tuple[type[exp.Expr], ...] = (exp.Count, exp.Sum, exp.Avg, exp.Min, exp.Max)
_COMPARISONS: tuple[type[exp.Expr], ...] = (
    exp.EQ,
    exp.NEQ,
    exp.LT,
    exp.LTE,
    exp.GT,
    exp.GTE,
    exp.Is,
    exp.In,
    exp.Between,
    exp.Like,
    exp.ILike,
)
def _expression_type(name: str) -> type[exp.Expr] | None:
    """按名称取 sqlglot 节点类型，兼容不同版本的节点命名。"""
    node_type = getattr(exp, name, None)
    if isinstance(node_type, type) and issubclass(node_type, exp.Expr):
        return node_type
    return None


_TRUNC_TYPES: tuple[type[exp.Expr], ...] = tuple(
    node_type
    for node_type in (
        _expression_type("TimestampTrunc"),
        _expression_type("DateTrunc"),
    )
    if node_type is not None
)
_QUERY_TYPES = (exp.Select, exp.Union, exp.Intersect, exp.Except, exp.Subquery)
_DATE_LITERAL = re.compile(r"^\d{4}-\d{2}-\d{2}")
_TIME_NAME_HINTS = ("timestamp", "date", "_at")

# 时间谓词语义归一化：把等价写法统一成规范形式，避免文本差异误触发 wrong_time_basis。
# 例：extract(year from col) = 2017  <=>  col >= '2017-01-01' and col < '2018-01-01'
_YEAR_EXTRACT_RE = re.compile(r"^extract\(year from (.+?)\) = (\d{4})$")
_YEAR_GE_RE = re.compile(r"^(.+?) >= '(\d{4})-01-01'$")
_YEAR_LT_RE = re.compile(r"^(.+?) < '(\d{4})-01-01'$")


@dataclass(frozen=True)
class Attribution:
    label: str
    failure_type: str = "semantic"
    source: str = "rule"
    detail: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "failure_type": self.failure_type,
            "source": self.source,
            "detail": self.detail,
            "evidence": self.evidence,
        }


@dataclass(frozen=True)
class SqlFeatures:
    """gold / pred 的结构特征，只保留归因规则需要的部分。"""

    tables: frozenset[str] = frozenset()
    join_keys: frozenset[str] = frozenset()
    join_pairs: frozenset[tuple[str, str]] = frozenset()
    join_sides: frozenset[str] = frozenset()
    time_columns: frozenset[str] = frozenset()
    time_units: frozenset[str] = frozenset()
    time_predicates: frozenset[str] = frozenset()
    filters: frozenset[str] = frozenset()
    group_by: frozenset[str] = frozenset()
    distinct: bool = False
    aggregate_signatures: frozenset[str] = frozenset()
    aggregate_args: frozenset[str] = frozenset()
    projection_columns: frozenset[str] = frozenset()
    select_count: int = 0
    limit: str | None = None
    order_by: frozenset[str] = frozenset()
    scalar_subquery: bool = False


def _parse(sql: str) -> exp.Expr | None:
    try:
        return sqlglot.parse_one(sql, read="postgres")
    except Exception:
        return None


def _find_all(tree: exp.Expr, node_types: tuple[type[exp.Expr], ...]) -> list[exp.Expr]:
    """find_all 接收变参类型；显式展开以通过静态类型检查。"""
    return list(tree.find_all(*node_types))


def _alias_map(tree: exp.Expr) -> tuple[dict[str, str], set[str]]:
    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    mapping: dict[str, str] = {}
    for table in tree.find_all(exp.Table):
        name = (table.name or "").lower()
        if not name or name in cte_names:
            continue
        mapping[(table.alias_or_name or name).lower()] = name
        mapping.setdefault(name, name)
    return mapping, cte_names


def _resolve_column(column: exp.Column, aliases: dict[str, str]) -> str:
    name = (column.name or "").lower()
    table = (column.table or "").lower()
    if not table:
        return name
    return f"{aliases.get(table, table)}.{name}"


def _normalize(node: exp.Expr, aliases: dict[str, str]) -> str:
    """去掉表别名、统一小写的表达式文本，用于结构比较。"""

    def replace(current: exp.Expr) -> exp.Expr:
        if not isinstance(current, exp.Column):
            return current
        resolved = _resolve_column(current, aliases)
        if "." in resolved:
            table, _, name = resolved.partition(".")
            return exp.column(name, table=table)
        return exp.column(resolved)

    try:
        return node.copy().transform(replace).sql(dialect="postgres").lower()
    except Exception:
        return node.sql(dialect="postgres").lower()


def normalize_sql(sql: str) -> str:
    """整条 SQL 的规范化文本，用于判断「是否等于某条候选 SQL」。"""
    tree = _parse(sql)
    if tree is None:
        return " ".join(sql.lower().split())
    aliases, _ = _alias_map(tree)
    return _normalize(tree, aliases)


def _looks_like_time(name: str) -> bool:
    lowered = name.lower()
    return any(hint in lowered for hint in _TIME_NAME_HINTS)


def _has_temporal_literal(node: exp.Expr) -> bool:
    if next(node.find_all(exp.Interval), None) is not None:
        return True
    return any(
        item.is_string and bool(_DATE_LITERAL.match(str(item.this)))
        for item in node.find_all(exp.Literal)
    )


def _top_select(tree: exp.Expr) -> exp.Select | None:
    node = tree
    while isinstance(node, (exp.Union, exp.Intersect, exp.Except, exp.Subquery)):
        node = node.this
    return node if isinstance(node, exp.Select) else None


def _select_alias_map(select: exp.Select | None) -> dict[str, exp.Expr]:
    if select is None:
        return {}
    mapping: dict[str, exp.Expr] = {}
    for projection in select.selects:
        if isinstance(projection, exp.Alias):
            mapping[projection.alias.lower()] = projection.this
    return mapping


def _group_by(tree: exp.Expr, aliases: dict[str, str]) -> frozenset[str]:
    keys: set[str] = set()
    for group in tree.find_all(exp.Group):
        select = group.find_ancestor(exp.Select)
        select_exprs = select.selects if select is not None else []
        select_aliases = _select_alias_map(select)
        for item in group.expressions:
            target = item
            if isinstance(item, exp.Literal) and item.is_int:
                index = int(item.this) - 1
                if 0 <= index < len(select_exprs):
                    target = select_exprs[index]
            elif isinstance(item, exp.Column) and not item.table:
                target = select_aliases.get(item.name.lower(), item)
            if isinstance(target, exp.Alias):
                target = target.this
            keys.add(_normalize(target, aliases))
    return frozenset(keys)


def _predicates(
    tree: exp.Expr, aliases: dict[str, str]
) -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    filters: set[str] = set()
    time_predicates: set[str] = set()
    time_columns: set[str] = set()

    clauses = list(tree.find_all(exp.Where)) + list(tree.find_all(exp.Having))
    for clause in clauses:
        for comparison in _find_all(clause, _COMPARISONS):
            columns = list(comparison.find_all(exp.Column))
            resolved = {_resolve_column(column, aliases) for column in columns}
            # IS NULL / IS NOT NULL 属于 null 策略（过滤条件），不是时间口径；
            # 即使列名含时间 hint，也归入 filters，避免无害的非空断言污染时间分布。
            is_null_check = isinstance(comparison, exp.Is)
            is_time = (
                not is_null_check
                and (
                    any(_looks_like_time(column.name or "") for column in columns)
                    or _has_temporal_literal(comparison)
                )
            )
            key = _normalize(comparison, aliases)
            if comparison.find_ancestor(exp.Not) is not None:
                key = f"not {key}"
            if is_time:
                time_predicates.add(key)
                time_columns |= resolved
            else:
                filters.add(key)

    return frozenset(filters), frozenset(time_predicates), frozenset(time_columns)


def _trunc_info(tree: exp.Expr, aliases: dict[str, str]) -> tuple[set[str], set[str]]:
    columns: set[str] = set()
    units: set[str] = set()

    for node in _find_all(tree, _TRUNC_TYPES):
        unit = node.args.get("unit")
        if unit is not None:
            units.add(str(unit).lower())
        inner = node.this
        if isinstance(inner, exp.Column):
            columns.add(_resolve_column(inner, aliases))
        else:
            columns |= {_resolve_column(c, aliases) for c in inner.find_all(exp.Column)}

    # 部分方言下 date_trunc 仍解析为普通函数调用
    for node in tree.find_all(exp.Anonymous):
        if (node.name or "").lower() != "date_trunc" or len(node.expressions) < 2:
            continue
        unit = node.expressions[0]
        if isinstance(unit, exp.Literal):
            units.add(str(unit.this).lower())
        columns |= {_resolve_column(c, aliases) for c in node.expressions[1].find_all(exp.Column)}

    return columns, units


def _joins(
    tree: exp.Expr, aliases: dict[str, str]
) -> tuple[frozenset[str], frozenset[tuple[str, str]], frozenset[str]]:
    keys: set[str] = set()
    pairs: set[tuple[str, str]] = set()
    sides: set[str] = set()

    for join in tree.find_all(exp.Join):
        sides.add(str(join.args.get("side") or "inner").lower())
        on = join.args.get("on")
        if not isinstance(on, exp.Expr):
            keys.add("cross")
            continue
        comparisons = _find_all(on, _COMPARISONS) or [on]
        for comparison in comparisons:
            keys.add(_normalize(comparison, aliases))
            table_names = {
                aliases.get((column.table or "").lower(), (column.table or "").lower())
                for column in comparison.find_all(exp.Column)
                if column.table
            }
            table_names.discard("")
            if len(table_names) >= 2:
                ordered = sorted(table_names)
                pairs.add((ordered[0], ordered[1]))

    return frozenset(keys), frozenset(pairs), frozenset(sides)


def _aggregates(
    tree: exp.Expr, aliases: dict[str, str]
) -> tuple[frozenset[str], frozenset[str]]:
    signatures: set[str] = set()
    arguments: set[str] = set()

    for aggregate in _find_all(tree, _AGGREGATES):
        inner = aggregate.this
        distinct = isinstance(inner, exp.Distinct)
        signatures.add(f"{aggregate.key}:{'distinct' if distinct else 'plain'}")
        if distinct:
            for item in inner.expressions:
                arguments.add(_normalize(item, aliases))
        elif inner is not None and not isinstance(inner, exp.Star):
            arguments.add(_normalize(inner, aliases))

    return frozenset(signatures), frozenset(arguments)


def extract_features(sql: str) -> SqlFeatures | None:
    """提取用于归因的 SQL 结构特征；解析失败或不是查询语句时返回 None。"""
    tree = _parse(sql)
    if tree is None or not isinstance(tree, _QUERY_TYPES):
        return None

    aliases, _ = _alias_map(tree)
    tables = frozenset(set(aliases.values()))
    join_keys, join_pairs, join_sides = _joins(tree, aliases)
    filters, time_predicates, time_columns = _predicates(tree, aliases)
    trunc_columns, time_units = _trunc_info(tree, aliases)
    aggregate_signatures, aggregate_args = _aggregates(tree, aliases)

    projection_columns: set[str] = set()
    scalar_subquery = False
    for select_stmt in tree.find_all(exp.Select):
        for projection in select_stmt.selects:
            projection_columns |= {
                _resolve_column(column, aliases)
                for column in projection.find_all(exp.Column)
            }
            if projection.find(exp.Subquery) is not None:
                scalar_subquery = True

    top = _top_select(tree)
    select_count = len(top.selects) if top is not None else 0
    distinct = bool(top.args.get("distinct")) if top is not None else False
    limit_node = top.args.get("limit") if top is not None else None
    limit = _normalize(limit_node, aliases) if isinstance(limit_node, exp.Expr) else None

    order_by: set[str] = set()
    order_node = top.args.get("order") if top is not None else None
    if isinstance(order_node, exp.Order):
        order_by = {_normalize(item, aliases) for item in order_node.expressions}

    time_columns |= {
        _resolve_column(column, aliases)
        for column in tree.find_all(exp.Column)
        if _looks_like_time(column.name or "")
        # IS NULL / IS NOT NULL 里的列是 null 策略，不是时间口径，不计入 time_columns。
        and column.find_ancestor(exp.Is) is None
    }

    return SqlFeatures(
        tables=tables,
        join_keys=join_keys,
        join_pairs=join_pairs,
        join_sides=join_sides,
        time_columns=frozenset(time_columns | trunc_columns),
        time_units=frozenset(time_units),
        time_predicates=time_predicates,
        filters=filters,
        group_by=_group_by(tree, aliases),
        distinct=distinct,
        aggregate_signatures=aggregate_signatures,
        aggregate_args=aggregate_args,
        projection_columns=frozenset(projection_columns),
        select_count=select_count,
        limit=limit,
        order_by=frozenset(order_by),
        scalar_subquery=scalar_subquery,
    )


def _diff(gold: frozenset[Any], pred: frozenset[Any]) -> dict[str, list[str]]:
    return {
        "gold": sorted(str(item) for item in gold - pred),
        "pred": sorted(str(item) for item in pred - gold),
    }


def _evidence(compare_reason: str, **diffs: dict[str, list[str]]) -> dict[str, Any]:
    payload: dict[str, Any] = {"compare_reason": compare_reason}
    payload.update(diffs)
    return payload


def _canonicalize_time_predicates(predicates: frozenset[str]) -> frozenset[str]:
    """把时间谓词归一化到语义等价类，避免写法差异误触发 wrong_time_basis。

    当前识别：
    - ``extract(year from col) = YYYY`` 与 ``col >= 'YYYY-01-01'`` +
      ``col < '(YYYY+1)-01-01'`` 等价，统一成 ``year:col:YYYY``。
    其他谓词原样保留。
    """
    result: set[str] = set(predicates)
    year_by_col: dict[str, set[str]] = {}

    for pred in list(result):
        match = _YEAR_EXTRACT_RE.match(pred)
        if match:
            col, year = match.group(1), match.group(2)
            result.discard(pred)
            year_by_col.setdefault(col, set()).add(year)

    ge_map: dict[tuple[str, str], str] = {}
    lt_map: dict[tuple[str, str], str] = {}
    for pred in list(result):
        match = _YEAR_GE_RE.match(pred)
        if match:
            ge_map[(match.group(1), match.group(2))] = pred
            continue
        match = _YEAR_LT_RE.match(pred)
        if match:
            lt_map[(match.group(1), match.group(2))] = pred
    for (col, year), pred_ge in ge_map.items():
        pred_lt = lt_map.get((col, str(int(year) + 1)))
        if pred_lt is not None:
            result.discard(pred_ge)
            result.discard(pred_lt)
            year_by_col.setdefault(col, set()).add(year)

    for col, years in year_by_col.items():
        for year in years:
            result.add(f"year:{col}:{year}")
    return frozenset(result)


def _table_diff_is_root_cause(gold: SqlFeatures, pred: SqlFeatures) -> bool:
    """判断表集合差异是否是失败根因（应判 wrong_table）。

    - 预测少表（gold 有但 pred 没有）：缺少必需的表 → 根因；
    - 预测多表（pred 是 gold 的严格超集）：多出来的表是附加的，不是根因 → 降级；
    - 替换（各有对方没有的表）：若存在更具体的口径差异（聚合参数 / 投影列不同），
      说明换表是为了取列或换口径，表差异是伴随现象 → 降级；否则是选错表 → 根因。
    """
    gold_only = gold.tables - pred.tables
    pred_only = pred.tables - gold.tables
    if gold_only and not pred_only:
        return True
    if pred_only and not gold_only:
        return False
    if gold.aggregate_args != pred.aggregate_args:
        return False
    if gold.projection_columns != pred.projection_columns:
        return False
    return True


def _join_involves(key: str, tables: frozenset[str]) -> bool:
    return any(table in key for table in tables)


def _effective_join(
    gold: SqlFeatures, pred: SqlFeatures, pred_only: frozenset[str]
) -> tuple[
    frozenset[str], frozenset[str], frozenset[tuple[str, str]], frozenset[tuple[str, str]]
]:
    """过滤掉涉及 pred_only 表的 join 特征。

    表差异非根因时（多表 / 换表取列），多出来或替换掉的 join 是伴随现象，
    不应触发 wrong_join_path。只比较不涉及 pred_only 表的 join 部分。
    """
    gold_keys = frozenset(k for k in gold.join_keys if not _join_involves(k, pred_only))
    pred_keys = frozenset(k for k in pred.join_keys if not _join_involves(k, pred_only))
    gold_pairs = frozenset(
        p for p in gold.join_pairs if not any(t in p for t in pred_only)
    )
    pred_pairs = frozenset(
        p for p in pred.join_pairs if not any(t in p for t in pred_only)
    )
    return gold_keys, pred_keys, gold_pairs, pred_pairs


def _attribute_non_join(
    gold: SqlFeatures,
    pred: SqlFeatures,
    gold_time: frozenset[str],
    pred_time: frozenset[str],
    compare_reason: str,
) -> Attribution | None:
    """按优先级检查 join 之外的结构差异；命中返回 Attribution，否则 None。"""
    if (
        gold.time_columns != pred.time_columns
        or gold.time_units != pred.time_units
        or gold_time != pred_time
    ):
        return Attribution(
            label="wrong_time_basis",
            detail="时间字段、时间粒度或区间口径不同",
            evidence=_evidence(
                compare_reason,
                time_columns=_diff(gold.time_columns, pred.time_columns),
                time_units=_diff(gold.time_units, pred.time_units),
                time_predicates=_diff(gold_time, pred_time),
            ),
        )

    if (
        gold.group_by != pred.group_by
        or gold.distinct != pred.distinct
        or gold.aggregate_signatures != pred.aggregate_signatures
    ):
        return Attribution(
            label="wrong_aggregation_grain",
            detail="分组维度、去重口径或聚合方式不同",
            evidence=_evidence(
                compare_reason,
                group_by=_diff(gold.group_by, pred.group_by),
                aggregate_signatures=_diff(
                    gold.aggregate_signatures, pred.aggregate_signatures
                ),
                distinct={"gold": [str(gold.distinct)], "pred": [str(pred.distinct)]},
            ),
        )

    if gold.filters != pred.filters:
        return Attribution(
            label="wrong_filter",
            detail="非时间过滤条件不同",
            evidence=_evidence(
                compare_reason, filters=_diff(gold.filters, pred.filters)
            ),
        )

    if (
        gold.projection_columns != pred.projection_columns
        or gold.aggregate_args != pred.aggregate_args
    ):
        return Attribution(
            label="wrong_column",
            detail="投影列或聚合参数不同",
            evidence=_evidence(
                compare_reason,
                projection_columns=_diff(gold.projection_columns, pred.projection_columns),
                aggregate_args=_diff(gold.aggregate_args, pred.aggregate_args),
            ),
        )

    if (
        gold.select_count != pred.select_count
        or gold.limit != pred.limit
        or gold.scalar_subquery != pred.scalar_subquery
        or gold.order_by != pred.order_by
    ):
        return Attribution(
            label="wrong_result_shape",
            detail="输出列数、LIMIT、排序或标量形态不同",
            evidence=_evidence(
                compare_reason,
                select_count={"gold": [str(gold.select_count)], "pred": [str(pred.select_count)]},
                limit={"gold": [str(gold.limit)], "pred": [str(pred.limit)]},
                order_by=_diff(gold.order_by, pred.order_by),
                scalar_subquery={
                    "gold": [str(gold.scalar_subquery)],
                    "pred": [str(pred.scalar_subquery)],
                },
            ),
        )

    return None


def _attribute_features(
    gold: SqlFeatures, pred: SqlFeatures, compare_reason: str
) -> Attribution:
    gold_time = _canonicalize_time_predicates(gold.time_predicates)
    pred_time = _canonicalize_time_predicates(pred.time_predicates)
    gold_only = gold.tables - pred.tables
    pred_only = pred.tables - gold.tables
    table_diff = gold.tables != pred.tables
    table_is_root = _table_diff_is_root_cause(gold, pred) if table_diff else False

    if table_diff and table_is_root:
        return Attribution(
            label="wrong_table",
            detail=f"gold 涉及表 {sorted(gold.tables)}，预测涉及表 {sorted(pred.tables)}",
            evidence=_evidence(
                compare_reason, tables=_diff(gold.tables, pred.tables)
            ),
        )

    if table_diff and not table_is_root:
        # 表差异非根因（多表 / 换表取列或口径）：先判定更具体的非 join 差异，
        # 伴随 join 只在没有更具体差异时才归因。
        result = _attribute_non_join(gold, pred, gold_time, pred_time, compare_reason)
        if result is not None:
            return result
        involved = gold_only | pred_only
        g_keys, p_keys, g_pairs, p_pairs = _effective_join(gold, pred, involved)
        if g_keys != p_keys or g_pairs != p_pairs:
            return Attribution(
                label="wrong_join_path",
                detail="连接关系、连接键或连接方式不同",
                evidence=_evidence(
                    compare_reason,
                    join_keys=_diff(g_keys, p_keys),
                    join_pairs=_diff(g_pairs, p_pairs),
                ),
            )
        return Attribution(
            label=UNKNOWN_LABEL,
            detail="结构特征未发现明确差异，需人工确认",
            evidence={"compare_reason": compare_reason},
        )

    if (
        gold.join_keys != pred.join_keys
        or gold.join_pairs != pred.join_pairs
        or gold.join_sides != pred.join_sides
    ):
        return Attribution(
            label="wrong_join_path",
            detail="连接关系、连接键或连接方式不同",
            evidence=_evidence(
                compare_reason,
                join_keys=_diff(gold.join_keys, pred.join_keys),
                join_pairs=_diff(gold.join_pairs, pred.join_pairs),
                join_sides=_diff(gold.join_sides, pred.join_sides),
            ),
        )

    result = _attribute_non_join(gold, pred, gold_time, pred_time, compare_reason)
    if result is not None:
        return result

    return Attribution(
        label=UNKNOWN_LABEL,
        detail="结构特征未发现明确差异，需人工确认",
        evidence={"compare_reason": compare_reason},
    )


def _match_ambiguous_candidate(
    sample: EvalSample,
    pred_sql: str,
    pred_result: SandboxResult | None,
    execute: Callable[[str], SandboxResult] | None,
) -> int | None:
    """判断预测是否采用了 gold 之外的另一条候选解释，返回候选下标。"""
    ambiguity = sample.ambiguity
    if ambiguity is None:
        return None

    candidates = list(ambiguity.candidate_sqls)
    pred_normalized = normalize_sql(pred_sql)
    gold_normalized = normalize_sql(sample.gold_sql)
    gold_index = next(
        (index for index, sql in enumerate(candidates) if normalize_sql(sql) == gold_normalized),
        None,
    )

    for index, candidate in enumerate(candidates):
        if index == gold_index:
            continue
        if normalize_sql(candidate) == pred_normalized:
            return index

    if pred_result is None or not pred_result.ok or execute is None:
        return None

    for index, candidate in enumerate(candidates):
        if index == gold_index:
            continue
        result = execute(candidate)
        if not result.ok:
            continue
        comparison = compare_result_sets(
            result.columns, result.rows, pred_result.columns, pred_result.rows
        )
        if comparison.equal:
            return index
    return None


def attribute_semantic(
    sample: EvalSample,
    pred_sql: str,
    *,
    pred_result: SandboxResult | None = None,
    compare_reason: str = "",
    execute: Callable[[str], SandboxResult] | None = None,
) -> Attribution:
    """对「执行成功但 EX=false」的样本给出语义归因。

    `execute` 用于判断预测是否等价于 ambiguous 样本的某条候选 SQL；
    不传时只做规范化文本匹配，保持纯静态、可单测。
    """
    matched = _match_ambiguous_candidate(sample, pred_sql, pred_result, execute)
    if matched is not None:
        assert sample.ambiguity is not None
        return Attribution(
            label="ambiguous_intent",
            detail=f"预测采用了另一种候选解释：{sample.ambiguity.slot}",
            evidence={
                "compare_reason": compare_reason,
                "slot": sample.ambiguity.slot,
                "user_intent": sample.ambiguity.user_intent,
                "candidate_index": matched,
                "candidate_sql": sample.ambiguity.candidate_sqls[matched],
            },
        )

    gold_features = extract_features(sample.gold_sql)
    pred_features = extract_features(pred_sql)
    if gold_features is None or pred_features is None:
        return Attribution(
            label=UNKNOWN_LABEL,
            detail="SQL 解析失败，无法提取结构特征",
            evidence={"compare_reason": compare_reason},
        )

    return _attribute_features(gold_features, pred_features, compare_reason)
