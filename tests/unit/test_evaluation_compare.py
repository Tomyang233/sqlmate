from datetime import datetime
from decimal import Decimal

import pytest

from sqlmate.evaluation.adjudication.compare import compare_result_sets


def test_identical_results():
    r = compare_result_sets(["a", "b"], [(1, "x")], ["a", "b"], [(1, "x")])
    assert r.equal


def test_row_order_ignored():
    r = compare_result_sets(
        ["a"], [(1,), (2,), (3,)], ["a"], [(3,), (1,), (2,)]
    )
    assert r.equal


def test_column_order_ignored():
    r = compare_result_sets(
        ["a", "b"], [(1, "x")], ["b", "a"], [("x", 1)]
    )
    assert r.equal


def test_alias_names_ignored():
    r = compare_result_sets(
        ["order_id"], [("o1",)], ["id"], [("o1",)]
    )
    assert r.equal


def test_float_tolerance():
    r = compare_result_sets(["v"], [(0.30000000000000004,)], ["v"], [(0.3,)])
    assert r.equal


def test_float_out_of_tolerance():
    r = compare_result_sets(["v"], [(1.0,)], ["v"], [(1.1,)])
    assert not r.equal


def test_decimal_vs_float():
    r = compare_result_sets(["v"], [(Decimal("12.34"),)], ["v"], [(12.34,)])
    assert r.equal


def test_null_equals_null():
    r = compare_result_sets(["v"], [(None,)], ["v"], [(None,)])
    assert r.equal


def test_null_not_equal_zero():
    r = compare_result_sets(["v"], [(None,)], ["v"], [(0,)])
    assert not r.equal


def test_duplicate_rows_multiset():
    gold = [(1,), (1,), (2,)]
    assert compare_result_sets(["a"], gold, ["a"], [(2,), (1,), (1,)]).equal
    assert not compare_result_sets(["a"], gold, ["a"], [(1,), (2,), (2,)]).equal


def test_column_count_mismatch():
    r = compare_result_sets(["a"], [(1,)], ["a", "b"], [(1, 2)])
    assert not r.equal
    assert "列数" in r.reason


def test_row_count_mismatch():
    r = compare_result_sets(["a"], [(1,)], ["a"], [(1,), (2,)])
    assert not r.equal


def test_datetime_equality():
    value = datetime(2018, 1, 1, 12, 30, 0)
    r = compare_result_sets(["t"], [(value,)], ["t2"], [(value,)])
    assert r.equal


def test_multiple_column_permutation():
    r = compare_result_sets(
        ["a", "b", "c"],
        [(1, "x", 9.5)],
        ["c", "a", "b"],
        [(9.5, 1, "x")],
    )
    assert r.equal


@pytest.mark.parametrize(
    ("gold_columns", "gold_rows", "pred_columns", "pred_rows", "expected", "reason_hint"),
    [
        # NaN 与 NaN 都按 NULL 处理
        (["v"], [(float("nan"),)], ["v"], [(float("nan"),)], True, None),
        # bool 不能与数字 1 混同
        (["v"], [(True,)], ["v"], [(1,)], False, "内容不一致"),
        # 数字与同字面量字符串不相等
        (["v"], [(1,)], ["v"], [("1",)], False, "内容不一致"),
        # 文本值必须参与比较，不同文本判不等
        (["v"], [("x",)], ["v"], [("y",)], False, "内容不一致"),
        # NULL 不能与文本 "None" 混同
        (["v"], [(None,)], ["v"], [("None",)], False, "内容不一致"),
        # 列名不同且超过 6 列：退化为按位置比较，同序相等
        (
            [f"c{i}" for i in range(7)],
            [tuple(range(7))],
            [f"x{i}" for i in range(7)],
            [tuple(range(7))],
            True,
            None,
        ),
        # 同上但列顺序不同：无法按名对齐，按位置比较判不等
        (
            [f"c{i}" for i in range(7)],
            [tuple(range(7))],
            [f"x{i}" for i in range(7)],
            [tuple(reversed(range(7)))],
            False,
            None,
        ),
        # 重复列名：走排列对齐，交换列值仍相等
        (["x", "x"], [(1, 2)], ["x", "x"], [(2, 1)], True, None),
        # 浮点只保留 6 位：第 7 位有差异仍视为相等
        (["v"], [(0.1234561,)], ["v"], [(0.1234562,)], True, None),
        # bytes 与 bytes 相等，但与同字面量文本不相等
        (["v"], [(b"x",)], ["v"], [(b"x",)], True, None),
        (["v"], [(b"x",)], ["v"], [("x",)], False, "内容不一致"),
        # bool / bytes / datetime 各自参与比较，取值不同必须判不等
        (["v"], [(True,)], ["v"], [(False,)], False, "内容不一致"),
        (["v"], [(b"x",)], ["v"], [(b"y",)], False, "内容不一致"),
        (
            ["v"],
            [(datetime(2018, 1, 1, 12, 30, 0),)],
            ["v"],
            [(datetime(2018, 1, 1, 12, 30, 1),)],
            False,
            "内容不一致",
        ),
        # 恰好 6 列且列名不同：仍走排列对齐（边界值）
        (
            [f"c{i}" for i in range(6)],
            [(tuple(range(6)))],
            [f"x{i}" for i in range(6)],
            [(tuple(reversed(range(6))))],
            True,
            None,
        ),
        # 一侧列名重复、另一侧唯一：不能按名对齐，按多重集判不等
        (["x", "x"], [(1, 2)], ["a", "b"], [(1, 3)], False, "内容不一致"),
        (["a", "b"], [(1, 3)], ["x", "x"], [(1, 2)], False, "内容不一致"),
    ],
)
def test_compare_boundary_table(
    gold_columns, gold_rows, pred_columns, pred_rows, expected, reason_hint
):
    result = compare_result_sets(gold_columns, gold_rows, pred_columns, pred_rows)
    assert result.equal is expected
    if reason_hint:
        assert reason_hint in result.reason
