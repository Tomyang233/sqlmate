"""M2 计分：固定分母、链式成功、Clear 误追问与 G4 配对判定。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from scripts.score_m2 import build_manifest, score_samples, target_ids
from sqlmate.evaluation.clarify.user_simulator import (
    OUTCOME_MATCHED,
    OUTCOME_UNMAPPED,
)
from sqlmate.evaluation.dataset.dataset import Ambiguity, EvalSample, load_samples


FROZEN_DEV_TARGET_IDS = [
    "ambiguous_001",
    "ambiguous_002",
    "ambiguous_003",
    "ambiguous_005",
    "ambiguous_006",
    "ambiguous_010",
    "ambiguous_011",
    "ambiguous_012",
    "ambiguous_013",
    "ambiguous_014",
    "ambiguous_023",
    "ambiguous_024",
    "ambiguous_025",
    "ambiguous_027",
    "ambiguous_031",
    "ambiguous_032",
    "ambiguous_034",
    "ambiguous_035",
    "ambiguous_037",
    "ambiguous_038",
    "ambiguous_048",
    "ambiguous_050",
]


def _sample(sample_id: str, category: str, slot: str | None = None) -> EvalSample:
    return EvalSample(
        id=sample_id,
        question=f"问题 {sample_id}",
        gold_sql="SELECT 1",
        category=category,
        split="dev",
        ambiguity=(
            Ambiguity(slot=slot, user_intent="意图", candidate_sqls=("SELECT 1", "SELECT 2"))
            if slot is not None
            else None
        ),
    )


def _record(
    sample: EvalSample,
    *,
    ex: bool,
    divergent: bool = False,
    asked_slot: str | None = None,
    outcome: str | None = None,
    final_turn: int = 1,
    attempt_count: int = 1,
) -> dict[str, Any]:
    return {
        "sample": {"id": sample.id, "category": sample.category},
        "final": {"ex": ex},
        "clarify": {
            "final_turn": final_turn,
            "detection": {"divergent": divergent},
            "asked_slot": asked_slot,
            "oracle_outcome": outcome,
            "max_turns": 2,
        },
        "attempts": [{"attempt": index} for index in range(1, attempt_count + 1)],
    }


def _fixtures() -> tuple[list[EvalSample], EvalSample, EvalSample, EvalSample]:
    first = _sample("ambiguous_001", "ambiguous", "sales_amount")
    second = _sample("ambiguous_002", "ambiguous", "time_range")
    clear = _sample("clear_001", "clear")
    return [first, second, clear], first, second, clear


def test_dev_gold_target_ids_match_frozen_manifest() -> None:
    gold = Path(__file__).resolve().parents[2] / "data" / "eval" / "gold.json"
    dev = [sample for sample in load_samples(gold) if sample.split == "dev"]
    assert target_ids(dev) == FROZEN_DEV_TARGET_IDS
    assert len(FROZEN_DEV_TARGET_IDS) == 22


def test_success_chain_uses_frozen_target_denominator() -> None:
    samples, first, second, clear = _fixtures()
    records = {
        first.id: _record(
            first,
            ex=True,
            divergent=True,
            asked_slot="sales_amount",
            outcome=OUTCOME_MATCHED,
            final_turn=2,
            attempt_count=2,
        ),
        second.id: _record(
            second,
            ex=False,
            divergent=True,
            asked_slot="time_range",
            outcome=OUTCOME_UNMAPPED,
            final_turn=2,
            attempt_count=2,
        ),
        clear.id: _record(clear, ex=True, divergent=True),
    }
    baseline = {
        first.id: _record(first, ex=False),
        second.id: _record(second, ex=False),
        clear.id: _record(clear, ex=True),
    }

    result = score_samples(samples, records, baseline, build_manifest(samples))

    assert result["denominators"]["target_total"] == 2
    assert result["target"]["detected"] == 2
    assert result["target"]["correct_slot"] == 2
    assert result["target"]["matched"] == 1
    assert result["target"]["final_ex"] == 1
    assert result["target"]["success"] == 1
    assert result["target"]["success_rate"] == 0.5
    assert result["clear_false_clarify"] == {
        "count": 1,
        "rate": 1.0,
        "ids": [clear.id],
    }
    assert result["gates"]["clear_false_clarify_zero"] is False
    assert result["g4_pass"] is False


def test_undetected_target_stays_in_denominator_and_g4_can_pass() -> None:
    samples, first, second, clear = _fixtures()
    records = {
        first.id: _record(
            first,
            ex=True,
            divergent=True,
            asked_slot="sales_amount",
            outcome=OUTCOME_MATCHED,
            final_turn=2,
            attempt_count=2,
        ),
        # 未检测的目标样本仍然是 2 条分母的一部分，不能评分时剔除
        second.id: _record(second, ex=False),
        clear.id: _record(clear, ex=True),
    }
    baseline = {
        first.id: _record(first, ex=False),
        second.id: _record(second, ex=False),
        clear.id: _record(clear, ex=True),
    }

    result = score_samples(samples, records, baseline, build_manifest(samples))

    assert result["target"]["detected"] == 1
    assert result["target"]["success"] == 1
    assert result["target"]["success_rate"] == 0.5
    assert result["paired"]["fixed_ids"] == [first.id]
    assert result["paired"]["unattributed_ambiguous_fixed_ids"] == []
    assert result["g4_pass"] is True


def test_regressions_unattributed_gains_and_turn_violations_fail_g4() -> None:
    samples, first, second, clear = _fixtures()
    records = {
        # 首轮正确但终态失败：登记正确→失败
        first.id: _record(first, ex=False),
        # 增益没有完成检测→问对→matched 链，不能记为澄清贡献
        second.id: _record(second, ex=True, final_turn=1),
        clear.id: _record(clear, ex=False),
    }
    records[second.id]["clarify"]["max_turns"] = 1
    records[second.id]["attempts"] = [{"attempt": 1}, {"attempt": 2}]
    baseline = {
        first.id: _record(first, ex=True),
        second.id: _record(second, ex=False),
        clear.id: _record(clear, ex=True),
    }

    result = score_samples(samples, records, baseline, build_manifest(samples))

    assert result["paired"]["regressed_ids"] == [first.id, clear.id]
    assert result["paired"]["unattributed_ambiguous_fixed_ids"] == [second.id]
    assert result["gates"]["improvements_attributed_to_clarification"] is False
    assert result["gates"]["total_ex_not_below_baseline"] is False
    assert result["gates"]["turns_bounded"] is False
    assert result["turn_violations"] == [{"id": second.id, "reason": "too_many_turns"}]
    assert result["g4_pass"] is False


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("target_count", 1),
        ("target_ids", ["ambiguous_001", "ambiguous_003"]),
        ("protocol_hash", "changed-protocol"),
        ("split", "test"),
    ],
)
def test_result_cannot_change_frozen_target_set(field, value) -> None:
    samples, first, second, clear = _fixtures()
    records = {sample.id: _record(sample, ex=True) for sample in samples}
    manifest = build_manifest(samples)
    # 每次仅篡改一个字段；同长度替换 id，避免数量校验掩盖 id 校验失效。
    manifest[field] = value

    with pytest.raises(ValueError, match="只允许 dev" if field == "split" else field):
        score_samples(samples, records, records, manifest)


def _passing_score_case():
    """一个澄清修复 + 一个未命中目标 + 两个正确 Clear；所有门均通过。"""
    samples, first, second, clear = _fixtures()
    extra_clear = _sample("clear_002", "clear")
    samples.append(extra_clear)
    baseline = {sample.id: _record(sample, ex=sample.category == "clear") for sample in samples}
    records = {sample.id: _record(sample, ex=sample.category == "clear") for sample in samples}
    records[first.id] = _record(
        first, ex=True, divergent=True, asked_slot="sales_amount",
        outcome=OUTCOME_MATCHED, final_turn=2, attempt_count=2,
    )
    return samples, records, baseline


@pytest.mark.parametrize("gate", [
    "ambiguous_ex_above_baseline",
    "improvements_attributed_to_clarification",
    "clear_false_clarify_zero",
    "total_ex_not_below_baseline",
    "turns_bounded",
    "no_test_samples",
])
def test_each_g4_gate_can_independently_reject(gate):
    """其他门全部通过，防止同时失败的条件掩盖某个门被删除。"""
    from dataclasses import replace

    samples, records, baseline = _passing_score_case()
    passing = score_samples(samples, records, baseline, build_manifest(samples))
    assert passing["g4_pass"] is True
    assert all(passing["gates"].values())

    if gate == "ambiguous_ex_above_baseline":
        baseline["ambiguous_001"]["final"]["ex"] = True
    elif gate == "improvements_attributed_to_clarification":
        records["ambiguous_001"]["clarify"]["final_turn"] = 1
    elif gate == "clear_false_clarify_zero":
        records["clear_001"]["clarify"]["detection"]["divergent"] = True
    elif gate == "total_ex_not_below_baseline":
        records["clear_001"]["final"]["ex"] = False
        records["clear_002"]["final"]["ex"] = False
    elif gate == "turns_bounded":
        records["clear_001"]["clarify"]["final_turn"] = 2
    elif gate == "no_test_samples":
        # 人工构造 split 标记，不加载或执行封存 test 样本。
        samples[-1] = replace(samples[-1], split="test")

    result = score_samples(samples, records, baseline, build_manifest(samples))
    assert result["gates"][gate] is False
    assert all(value for key, value in result["gates"].items() if key != gate)
    assert result["g4_pass"] is False


@pytest.mark.parametrize(("field", "value"), [
    ("detection", {"divergent": False}),
    ("asked_slot", "time_range"),
    ("oracle_outcome", OUTCOME_UNMAPPED),
    ("final_turn", 1),
    ("ex", False),
])
def test_success_requires_every_link(field, value):
    samples, records, baseline = _passing_score_case()
    record = records["ambiguous_001"]
    # 故意损坏单个轨迹字段，验证其余真值不能绕过这项必要条件。
    if field == "ex":
        record["final"][field] = value
    else:
        record["clarify"][field] = value
    result = score_samples(samples, records, baseline, build_manifest(samples))
    assert result["target"]["success"] == 0
    assert result["target"]["success_rate"] == 0.0
    assert result["denominators"]["target_total"] == 2


@pytest.mark.parametrize("side", ["candidate", "baseline"])
@pytest.mark.parametrize("change", ["missing", "extra"])
def test_score_rejects_unpaired_samples(side, change):
    samples, records, baseline = _passing_score_case()
    target = records if side == "candidate" else baseline
    if change == "missing":
        target.pop("clear_001")
    else:
        extra = _sample("clear_999", "clear")
        target[extra.id] = _record(extra, ex=True)
    with pytest.raises(ValueError, match="同一套 dev 全量样本"):
        score_samples(samples, records, baseline, build_manifest(samples))


@pytest.mark.parametrize(("field", "value", "reason"), [
    ("max_turns", None, "missing_max_turns"),
    ("max_turns", 0, "missing_max_turns"),
    ("max_turns", "2", "missing_max_turns"),
    ("final_turn", None, "invalid_final_turn"),
    ("final_turn", "1", "invalid_final_turn"),
    ("final_turn", 0, "invalid_final_turn"),
    ("final_turn", 2, "invalid_final_turn"),
])
def test_invalid_turn_metadata_is_reported(field, value, reason):
    samples, records, baseline = _passing_score_case()
    records["clear_001"]["clarify"][field] = value
    result = score_samples(samples, records, baseline, build_manifest(samples))
    assert result["turn_violations"] == [{"id": "clear_001", "reason": reason}]
    assert result["gates"]["turns_bounded"] is False
    assert result["g4_pass"] is False


def test_paired_counts_and_rates_have_independent_expected_values():
    samples, records, baseline = _passing_score_case()
    records["clear_001"]["final"]["ex"] = False
    baseline["ambiguous_002"]["final"]["ex"] = True
    result = score_samples(samples, records, baseline, build_manifest(samples))
    assert result["paired"]["fixed_ids"] == ["ambiguous_001"]
    assert result["paired"]["regressed_ids"] == ["ambiguous_002", "clear_001"]
    assert result["paired"]["net"] == -1
    assert result["ex"] == {
        "baseline_total": 3, "total": 2, "baseline_ambiguous": 1, "ambiguous": 1,
    }


def test_single_target_is_valid_but_empty_target_is_rejected():
    samples, records, baseline = _passing_score_case()
    # 仅保留第一个目标和 Clear，合法分母 1 不得误判为空。
    samples = [sample for sample in samples if sample.id != "ambiguous_002"]
    records.pop("ambiguous_002")
    baseline.pop("ambiguous_002")
    manifest = build_manifest(samples)
    assert manifest["version"] == 1
    result = score_samples(samples, records, baseline, manifest)
    assert result["version"] == 1
    assert result["target"]["success_rate"] == 1.0
    samples = [sample for sample in samples if sample.category == "clear"]
    records = {sample.id: records[sample.id] for sample in samples}
    baseline = {sample.id: baseline[sample.id] for sample in samples}
    with pytest.raises(ValueError, match="目标集为空"):
        score_samples(samples, records, baseline, build_manifest(samples))


def test_success_and_false_clarification_rates_use_distinct_denominators():
    samples, records, baseline = _passing_score_case()
    for sample in [
        _sample("ambiguous_003", "ambiguous", "null_policy"),
        _sample("clear_003", "clear"),
    ]:
        samples.append(sample)
        records[sample.id] = _record(sample, ex=False)
        baseline[sample.id] = _record(sample, ex=False)
    records["clear_001"]["clarify"]["asked_slot"] = "sales_amount"
    result = score_samples(samples, records, baseline, build_manifest(samples))
    assert result["target"]["success_rate"] == 0.3333
    assert result["clear_false_clarify"] == {
        "count": 1, "rate": 0.3333, "ids": ["clear_001"],
    }


def test_acceptance_thresholds_match_frozen_dev_protocol():
    from scripts import score_m2

    assert (
        score_m2.M2_DEV_TARGET_COUNT, score_m2.M2_DEV_CLEAR_COUNT,
        score_m2.M2_DEV_TOTAL, score_m2.M2_BASELINE_AMBIGUOUS_EX,
        score_m2.M2_BASELINE_TOTAL_EX,
    ) == (22, 83, 140, 23, 119)
