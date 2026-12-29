"""Hard semantic constraints on candidate SQL derived from general business semantics.

Checks are pure functions over the online question, clarification and candidate SQL.
They never reference sample IDs, gold SQL or execution results, and reuse the existing
repair-hint revision loop instead of adding new terminal states.
"""

from __future__ import annotations

import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

PROBE_CONSTRAINT_MISMATCH = "probe_constraint_mismatch"
PROBE_CONSTRAINT_VERSION = "1"

_TIME_COLUMNS = frozenset({
    "order_purchase_timestamp", "order_approved_at",
    "order_delivered_carrier_date", "order_delivered_customer_date",
    "order_estimated_delivery_date", "shipping_limit_date",
})

_DURATION = re.compile(
    r"(?:平均|总)?(?:配送|送达|交付|运输|处理)?(?:天数|时长|多少天|几天)"
    r"|(?:相差|间隔|历时|花费)[^，。？！；\n]{0,8}(?:天|日)"
    r"|(?:天|日)数(?:是|为|多少)"
)
_DATE_OUTPUT = re.compile(
    r"(?:第一次|最后一次|首单|末单|最早|最晚)[^，。？！；\n]{0,8}(?:日期|下单日)"
    r"|(?:日期|哪天)(?:分别)?是"
)
_RELATIVE_WINDOW = re.compile(r"最近|近\s*\d+|最新|此前\s*\d+|过去\s*\d+")
_ABSOLUTE_CUTOFF = re.compile(r"截至|截止|之前|早于|不含|排除|以前|到\s*\d{4}[-/.年]")
_EPOCH_DAYS = re.compile(r"86400|EXTRACT\s*\(\s*EPOCH", re.I)

_HINTS = {
    "duration_days": (
        "该候选直接对两个日期或时间戳列相减，返回整数天或 interval，与按天数统计的数值口径不符。"
        "请把时长写成 EXTRACT(EPOCH FROM (t2 - t1)) / 86400.0 输出数值天，"
        "保留原筛选条件和分组口径。"
    ),
    "date_output": (
        "该候选的日期输出列保留了 timestamp，题干要求的是日期。"
        "请对投影中的 MIN / MAX 时间列加 ::date，保留原筛选和分组口径。"
    ),
    "time_anchor": (
        "该候选以相对窗口的最晚时间为锚点时使用了排他上界，漏掉了锚点当天的事件。"
        "请把上界改为 <= 锚点（如 <= (SELECT MAX(...) FROM ...)），保留原下界和筛选口径。"
    ),
}


def _is_time_column(node: exp.Expr | None) -> bool:
    return isinstance(node, exp.Column) and node.name in _TIME_COLUMNS


def _unwrapped_date_sub(tree: exp.Expr) -> bool:
    """True when two time columns are subtracted without EXTRACT(EPOCH ...) / 86400.0."""
    for node in tree.find_all(exp.Sub):
        if not (_is_time_column(node.this) and _is_time_column(node.expression)):
            continue
        ancestor = node.parent
        wrapped = False
        while ancestor is not None:
            if isinstance(ancestor, exp.Extract) and ancestor.this and ancestor.this.name.upper() == "EPOCH":
                wrapped = True
                break
            if isinstance(ancestor, exp.Select):
                break
            ancestor = ancestor.parent
        if not wrapped:
            return True
    return False


def _min_max_timestamp_without_date(tree: exp.Expr) -> bool:
    """True when a projected MIN/MAX of a time column is not cast to date."""
    for node in tree.find_all(exp.Min, exp.Max):
        if not _is_time_column(node.this):
            continue
        parent = node.parent
        if isinstance(parent, (exp.Cast, exp.TryCast)) and parent.to:
            target = parent.to
            dtype = getattr(target, "this", None)
            if dtype == exp.DataType.Type.DATE or target.sql(dialect="postgres").upper() == "DATE":
                continue
        return True
    return False


def _exclusive_anchor_upper_bound(tree: exp.Expr) -> bool:
    """True when a relative window uses `<` against a MAX(...) anchor subquery."""
    for node in tree.find_all(exp.LT):
        if not _is_time_column(node.this):
            continue
        right = node.expression
        if isinstance(right, exp.Paren):
            right = right.this
        if isinstance(right, exp.Subquery) and right.find(exp.Max) is not None:
            return True
    return False


def probe_constraint_feedback(
    question: str,
    clarification: str | None,
    sql: str,
) -> tuple[str, str] | None:
    """Return a stable constraint kind and repair hint, or None when no hard constraint fires."""
    try:
        tree = normalize_identifiers(sqlglot.parse_one(sql, read="postgres"), dialect="postgres")
    except SqlglotError:
        return None
    text = f"{question}\n{clarification or ''}"

    if _DURATION.search(text) and not _EPOCH_DAYS.search(sql) and _unwrapped_date_sub(tree):
        return "duration_days", _HINTS["duration_days"]

    if _DATE_OUTPUT.search(text) and _min_max_timestamp_without_date(tree):
        return "date_output", _HINTS["date_output"]

    if (
        _RELATIVE_WINDOW.search(text)
        and not _ABSOLUTE_CUTOFF.search(text)
        and _exclusive_anchor_upper_bound(tree)
    ):
        return "time_anchor", _HINTS["time_anchor"]

    return None
