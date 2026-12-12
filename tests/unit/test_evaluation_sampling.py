"""快速小切片选择（docs/experiment_protocol.md §3）。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from sqlmate.evaluation.dataset.sampling import (
    FAST_SLICE_DEFAULT_SIZE,
    FAST_SLICE_SEED,
    select_fast_slice,
)


def _samples(ids: list[str], category: str) -> list[SimpleNamespace]:
    return [SimpleNamespace(id=i, category=category) for i in ids]


def test_defaults_are_protocol_constants():
    assert FAST_SLICE_DEFAULT_SIZE == 40
    assert FAST_SLICE_SEED == 42


def test_selects_exactly_size_and_keeps_original_order():
    samples = _samples([f"c{i}" for i in range(50)], "clear") + _samples(
        [f"e{i}" for i in range(50)], "edge"
    )
    selected = select_fast_slice(samples, size=40, seed=42)
    assert len(selected) == 40
    # 全部来自原集合
    assert {s.id for s in selected} <= {s.id for s in samples}
    # 返回顺序与原数据集一致
    original_index = {s.id: i for i, s in enumerate(samples)}
    ids = [s.id for s in selected]
    assert ids == sorted(ids, key=lambda i: original_index[i])


def test_deterministic_same_seed_same_ids():
    samples = _samples([f"c{i}" for i in range(80)], "clear") + _samples(
        [f"e{i}" for i in range(80)], "edge"
    )
    first = [s.id for s in select_fast_slice(samples, size=30, seed=7)]
    second = [s.id for s in select_fast_slice(samples, size=30, seed=7)]
    assert first == second


def test_stratified_proportions_preserved():
    # 50/50，抽 40 → 配额四舍五入后各 20。
    samples = _samples([f"c{i}" for i in range(50)], "clear") + _samples(
        [f"e{i}" for i in range(50)], "edge"
    )
    selected = select_fast_slice(samples, size=40, seed=42)
    counts: dict[str, int] = {}
    for s in selected:
        counts[s.category] = counts.get(s.category, 0) + 1
    assert counts == {"clear": 20, "edge": 20}


def test_size_at_least_total_returns_all():
    samples = _samples(["a", "b", "c"], "clear")
    selected = select_fast_slice(samples, size=10)
    assert [s.id for s in selected] == ["a", "b", "c"]


def test_size_zero_raises():
    with pytest.raises(ValueError):
        select_fast_slice(_samples(["a"], "clear"), size=0)


def test_empty_input_returns_empty():
    assert select_fast_slice([], size=40) == []


@pytest.mark.parametrize(("size", "expected_ids"), [
    (1, ["a"]),  # 三个 1/3 配额均舍为 0，需补齐一条。
    (2, ["b", "c"]),  # 三个 2/3 配额均入为 1，需扣减一条。
    (3, ["a", "b", "c"]),  # size == total 边界。
])
def test_rounding_adjustment_preserves_requested_size(size, expected_ids):
    samples = _samples(["a"], "a") + _samples(["b"], "b") + _samples(["c"], "c")
    selected = select_fast_slice(samples, size=size, seed=42)
    assert [sample.id for sample in selected] == expected_ids
    assert len({sample.id for sample in selected}) == size


def test_seed_changes_selection_without_changing_input_or_global_rng():
    import random

    samples = _samples([f"c{i}" for i in range(80)], "clear")
    original = list(samples)
    state = random.getstate()
    first = [sample.id for sample in select_fast_slice(samples, size=10, seed=7)]
    second = [sample.id for sample in select_fast_slice(samples, size=10, seed=42)]
    assert len(first) == len(second) == 10
    assert first != second
    assert samples == original
    assert random.getstate() == state


@pytest.mark.parametrize(("size", "expected_ids"), [(2, ["a", "b"]), (3, ["c", "d", "e"])])
def test_rounding_adjustment_can_require_multiple_steps(size, expected_ids):
    samples = [sample for name in "abcde" for sample in _samples([name], name)]
    selected = select_fast_slice(samples, size=size, seed=42)
    assert [sample.id for sample in selected] == expected_ids


def test_quota_adjustment_skips_saturated_stratum():
    samples = _samples(["a"], "a") + [
        sample for name in "bcde" for sample in _samples([f"{name}{i}" for i in range(4)], name)
    ]
    selected = select_fast_slice(samples, size=10, seed=42)
    assert len(selected) == len({sample.id for sample in selected}) == 10
    assert {name: sum(sample.category == name for sample in selected) for name in "abcde"} == {
        "a": 1, "b": 3, "c": 2, "d": 2, "e": 2,
    }


def test_quota_reduction_skips_zero_quota():
    samples = _samples(["a"], "a") + [
        sample for name in "bcd" for sample in _samples([f"{name}{i}" for i in range(3)], name)
    ]
    selected = select_fast_slice(samples, size=5, seed=42)
    assert len(selected) == len({sample.id for sample in selected}) == 5
    assert {name: sum(sample.category == name for sample in selected) for name in "abcd"} == {
        "a": 0, "b": 1, "c": 2, "d": 2,
    }


def test_multi_step_reduction_visits_distinct_nonempty_strata():
    samples = [
        sample for name in "abcde" for sample in _samples([f"{name}{i}" for i in range(3)], name)
    ]
    selected = select_fast_slice(samples, size=8, seed=42)
    assert len(selected) == len({sample.id for sample in selected}) == 8
    assert {name: sum(sample.category == name for sample in selected) for name in "abcde"} == {
        "a": 1, "b": 1, "c": 2, "d": 2, "e": 2,
    }
