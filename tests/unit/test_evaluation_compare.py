from datetime import datetime
from decimal import Decimal

from sqlmate.evaluation.compare import compare_result_sets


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
