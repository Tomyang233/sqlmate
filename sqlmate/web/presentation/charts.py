"""结果集 → 固定四类图（柱 / 折 / 饼 / 表）：规则优先，LLM 仅兜底。

只读结果集的列名、值与形状，不读取用户问题、gold 或评测标注。规则无法给出
可靠图型时，才让 ``fast`` 模型在固定枚举内选一次；模型输出非法或调用失败
一律回退表格，保证页面不会因为选图失败而空白。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal, Sequence, cast

from langchain_core.messages import HumanMessage, SystemMessage

from sqlmate.agent.generate import content_to_text
from sqlmate.llm import create_chat_model

ChartType = Literal["bar", "line", "pie", "table"]

CHART_TYPES: tuple[ChartType, ...] = ("bar", "line", "pie", "table")
PIE_MAX_SLICES = 6
LINE_MIN_POINTS = 2
BAR_MAX_ROWS = 30
LLM_MAX_ROWS = 50

ColumnKind = Literal["number", "temporal", "category", "unknown"]

CHART_SELECTOR_PROMPT = """你是数据可视化选图器。根据列名与少量样例行，为结果集选择最合适的展示方式。
可选值只有四个：
- bar：类别之间的数值对比
- line：时间序列趋势
- pie：少量类别的占比构成
- table：无法用图表清晰表达，或数值维度过多

只输出一行 JSON：{"type":"bar|line|pie|table"}，不要解释。"""


@dataclass(frozen=True)
class ChartSpec:
    """一次选图的结果；``table`` 不带 ECharts option，由前端直接渲染表格。"""

    type: ChartType
    source: str
    option: dict[str, Any] | None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "source": self.source,
            "option": self.option,
            "reason": self.reason,
        }


def build_chart(
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
    *,
    model: Any | None = None,
) -> ChartSpec:
    """按规则选图；规则判为表格且有可解释的类别 + 数值时再问一次模型。"""
    names = list(columns)
    data = [list(row) for row in rows]

    if not data or len(names) < 2:
        return ChartSpec("table", "rule", None, "empty_or_single_column")
    if len(data) < 2:
        return ChartSpec("table", "rule", None, "single_row")

    kinds: list[ColumnKind] = column_kinds(names, data)
    numeric = [index for index, kind in enumerate(kinds) if kind == "number"]
    temporal = [index for index, kind in enumerate(kinds) if kind == "temporal"]
    categories = [index for index, kind in enumerate(kinds) if kind == "category"]

    if not numeric:
        return ChartSpec("table", "rule", None, "no_numeric_column")

    if temporal and len(data) >= LINE_MIN_POINTS:
        return ChartSpec(
            "line",
            "rule",
            _cartesian_option("line", names, data, temporal[0], numeric),
            "temporal_series",
        )

    if len(categories) == 1:
        category = categories[0]
        distinct = len({display_label(row[category]) for row in data})
        if len(numeric) == 1 and 2 <= distinct <= PIE_MAX_SLICES:
            return ChartSpec(
                "pie",
                "rule",
                _pie_option(names, data, category, numeric[0]),
                "low_cardinality_category",
            )
        return ChartSpec(
            "bar",
            "rule",
            _cartesian_option("bar", names, data, category, numeric),
            "category_comparison",
        )

    if 2 <= len(categories) and len(numeric) == 1 and len(data) <= BAR_MAX_ROWS:
        return ChartSpec(
            "bar",
            "rule",
            _cartesian_option(
                "bar", names, data, categories[0], numeric, group_columns=categories
            ),
            "category_pair_comparison",
        )

    # 纯数值宽表：没有可用的类别或时间轴，规则只能给表格；这里有界地问一次模型，
    # 让它在柱 / 折 / 表之间选，模型不可用或输出非法则保持表格。
    if not categories and not temporal and len(numeric) >= 2 and len(data) <= LLM_MAX_ROWS:
        selected = _llm_choose(names, data, model)
        if selected is not None and selected != "table":
            option = _option_for(selected, names, data, kinds)
            if option is not None:
                return ChartSpec(selected, "llm", option, "llm_fallback")

    return ChartSpec("table", "rule", None, "unresolved_shape")


def column_kinds(
    columns: Sequence[str], rows: Sequence[Sequence[Any]]
) -> list[ColumnKind]:
    """按值判断每列的类型；解释层（阶段 6.1）与选图共用同一口径。"""
    data = [list(row) for row in rows]
    return [_column_kind([row[index] for row in data]) for index in range(len(columns))]


def parse_chart_type(text: str) -> ChartType | None:
    """解析模型输出；只接受固定枚举，容忍围栏与多写的一行解释。"""
    raw = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", raw, re.IGNORECASE | re.DOTALL)
    if fenced:
        raw = fenced.group(1)
    match = re.search(r"\b(bar|line|pie|table)\b", raw.lower())
    if match is None:
        return None
    return cast(ChartType, match.group(1))


def _llm_choose(
    columns: list[str],
    rows: list[list[Any]],
    model: Any | None,
) -> ChartType | None:
    try:
        if model is None:
            model = create_chat_model(role="fast", streaming=False, temperature=0.0)
        payload = {
            "columns": columns,
            "row_count": len(rows),
            "sample_rows": [[_jsonable(value) for value in row] for row in rows[:3]],
        }
        response = model.invoke(
            [
                SystemMessage(content=CHART_SELECTOR_PROMPT),
                HumanMessage(content=json.dumps(payload, ensure_ascii=False)),
            ]
        )
        return parse_chart_type(content_to_text(response.content))
    except Exception:
        return None


def _option_for(
    chart_type: ChartType,
    columns: list[str],
    rows: list[list[Any]],
    kinds: list[ColumnKind],
) -> dict[str, Any] | None:
    numeric = [index for index, kind in enumerate(kinds) if kind == "number"]
    temporal = [index for index, kind in enumerate(kinds) if kind == "temporal"]
    categories = [index for index, kind in enumerate(kinds) if kind == "category"]
    if not numeric:
        return None
    if chart_type == "pie":
        if not categories:
            return None
        return _pie_option(columns, rows, categories[0], numeric[0])
    if chart_type in ("bar", "line"):
        x_index = temporal[0] if temporal else (categories[0] if categories else None)
        return _cartesian_option(chart_type, columns, rows, x_index, numeric)
    return None


def _cartesian_option(
    chart_type: Literal["bar", "line"],
    columns: list[str],
    rows: list[list[Any]],
    x_index: int | None,
    value_indices: list[int],
    *,
    group_columns: list[int] | None = None,
) -> dict[str, Any]:
    if x_index is None:
        x_values = [str(index + 1) for index in range(len(rows))]
    elif group_columns:
        x_values = [
            " · ".join(display_label(row[index]) for index in [x_index, *group_columns[1:]])
            for row in rows
        ]
    else:
        x_values = [display_label(row[x_index]) for row in rows]

    series = []
    for index in value_indices:
        item: dict[str, Any] = {
            "name": columns[index],
            "type": chart_type,
            "data": [_number(row[index]) for row in rows],
        }
        if chart_type == "line":
            item["showSymbol"] = len(rows) <= BAR_MAX_ROWS
        series.append(item)

    return {
        "tooltip": {"trigger": "axis"},
        "legend": {"data": [columns[index] for index in value_indices]},
        "grid": {"left": 56, "right": 24, "top": 48, "bottom": 64},
        "xAxis": {
            "type": "category",
            "data": x_values,
            "axisLabel": {"rotate": 30 if len(x_values) > 6 else 0},
        },
        "yAxis": {"type": "value"},
        "series": series,
    }


def _pie_option(
    columns: list[str],
    rows: list[list[Any]],
    category_index: int,
    value_index: int,
) -> dict[str, Any]:
    return {
        "tooltip": {"trigger": "item"},
        "legend": {"type": "scroll", "bottom": 0},
        "series": [
            {
                "name": columns[value_index],
                "type": "pie",
                "radius": ["35%", "65%"],
                "avoidLabelOverlap": True,
                "data": [
                    {"name": display_label(row[category_index]), "value": _number(row[value_index])}
                    for row in rows
                ],
            }
        ],
    }


def _column_kind(values: list[Any]) -> ColumnKind:
    non_null = [value for value in values if value is not None]
    if not non_null:
        return "unknown"
    if all(_is_number(value) for value in non_null):
        return "number"
    if all(_is_temporal(value) for value in non_null):
        return "temporal"
    return "category"


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)


def _is_temporal(value: Any) -> bool:
    return isinstance(value, (datetime, date))


def display_label(value: Any) -> str:
    """把结果单元格转成可读文本；解释层（阶段 6.1）复用。"""
    if value is None:
        return "（空）"
    if isinstance(value, (datetime, date)):
        return _datetime_text(value)
    return str(value)


def _datetime_text(value: datetime | date) -> str:
    if isinstance(value, datetime):
        if value.hour == 0 and value.minute == 0 and value.second == 0:
            return value.strftime("%Y-%m-%d")
        return value.strftime("%Y-%m-%d %H:%M")
    return value.isoformat()


def _number(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (int, float)):
        return value
    return None


def _jsonable(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return _datetime_text(value)
    if isinstance(value, Decimal):
        return float(value)
    return value
