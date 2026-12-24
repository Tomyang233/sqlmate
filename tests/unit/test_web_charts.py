"""阶段 6.0 图表选择：规则优先、LLM 兜底与 JSON 安全。"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

from sqlmate.web.presentation.charts import build_chart, parse_chart_type


class _Model:
    def __init__(self, content: str) -> None:
        self.content = content
        self.calls = 0

    def invoke(self, messages):
        self.calls += 1
        return SimpleNamespace(content=self.content)


class _ExplodingModel:
    def invoke(self, messages):
        raise AssertionError("规则已判定时不应调用模型")


def test_category_with_many_values_uses_bar():
    rows = [(f"品类{index}", index) for index in range(7)]
    spec = build_chart(["category", "sales"], rows)
    assert spec.type == "bar"
    assert spec.source == "rule"
    assert spec.option is not None
    assert spec.option["xAxis"]["data"][0] == "品类0"
    assert spec.option["series"][0]["type"] == "bar"


def test_low_cardinality_single_measure_uses_pie():
    rows = [("a", 1), ("b", 2), ("c", 3)]
    spec = build_chart(["category", "sales"], rows)
    assert spec.type == "pie"
    assert spec.option is not None
    assert spec.option["series"][0]["data"][1] == {"name": "b", "value": 2}


def test_temporal_series_uses_line_with_iso_labels():
    rows = [
        (datetime(2017, 1, 1), 10),
        (datetime(2017, 2, 1), 12),
        (datetime(2017, 3, 1), 9),
    ]
    spec = build_chart(["month", "sales"], rows)
    assert spec.type == "line"
    assert spec.option is not None
    assert spec.option["xAxis"]["data"] == ["2017-01-01", "2017-02-01", "2017-03-01"]
    assert spec.option["series"][0]["type"] == "line"


def test_single_row_stays_table():
    spec = build_chart(["category", "sales"], [("a", 10)])
    assert spec.type == "table"
    assert spec.option is None
    assert spec.reason == "single_row"


def test_single_column_stays_table():
    spec = build_chart(["total"], [(Decimal("12.5"),)])
    assert spec.type == "table"


def test_text_only_columns_stay_table():
    spec = build_chart(["a", "b"], [("x", "y"), ("p", "q")])
    assert spec.type == "table"
    assert spec.reason == "no_numeric_column"


def test_multiple_numeric_columns_share_bar_series():
    rows = [("a", 1, 2), ("b", 3, 4)]
    spec = build_chart(["category", "x", "y"], rows)
    assert spec.type == "bar"
    assert spec.option is not None
    assert [series["name"] for series in spec.option["series"]] == ["x", "y"]


def test_two_categories_combine_axis_labels():
    rows = [("SP", "A", 1), ("SP", "B", 2)]
    spec = build_chart(["state", "city", "value"], rows)
    assert spec.type == "bar"
    assert spec.option is not None
    assert spec.option["xAxis"]["data"] == ["SP · A", "SP · B"]


def test_rule_decided_chart_never_calls_model():
    spec = build_chart(["category", "sales"], [("a", 1), ("b", 2), ("c", 3)],
                       model=_ExplodingModel())
    assert spec.type == "pie"
    assert spec.source == "rule"


def test_numeric_wide_table_falls_back_to_model():
    rows = [(1, 2), (3, 4), (5, 6)]
    model = _Model('{"type":"line"}')
    spec = build_chart(["x", "y"], rows, model=model)
    assert model.calls == 1
    assert spec.type == "line"
    assert spec.source == "llm"
    assert spec.option is not None
    assert spec.option["xAxis"]["data"] == ["1", "2", "3"]


def test_model_invalid_output_keeps_table():
    rows = [(1, 2), (3, 4), (5, 6)]
    spec = build_chart(["x", "y"], rows, model=_Model("用饼图更好看"))
    assert spec.type == "table"
    assert spec.source == "rule"


def test_model_exception_keeps_table():
    class _BrokenModel:
        def invoke(self, messages):
            raise RuntimeError("gateway down")

    rows = [(1, 2), (3, 4), (5, 6)]
    spec = build_chart(["x", "y"], rows, model=_BrokenModel())
    assert spec.type == "table"


def test_parse_chart_type_tolerates_fences_and_text():
    assert parse_chart_type('```json\n{"type":"bar"}\n```') == "bar"
    assert parse_chart_type("我认为用 pie 更合适") == "pie"
    assert parse_chart_type("linear") is None
    assert parse_chart_type("") is None


def test_chart_option_is_json_serializable():
    rows = [
        (datetime(2020, 5, 1), Decimal("1.5")),
        (datetime(2020, 6, 1), Decimal("2.5")),
    ]
    spec = build_chart(["month", "amount"], rows)
    payload = json.dumps(spec.to_dict(), ensure_ascii=False)
    assert '"line"' in payload
