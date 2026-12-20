"""report_run 的取数口径与区间计算测试。

重点守住多轮回退：终态必须由 clarify.final_turn 决定，
不能因为 final.attempt_count 是总轮数而误取最后一轮。
"""

from scripts.report_run import (
    _bootstrap_stat_ci,
    _execution_ok,
    _final_attempt,
    _record_latency,
)


def _record(*, final_turn: int, attempts: list[dict]) -> dict:
    return {
        "sample": {"id": "s1"},
        "clarify": {"final_turn": final_turn},
        "final": {"ex": False, "attempt_count": len(attempts)},
        "attempts": attempts,
    }


def test_final_attempt_uses_final_turn_not_attempt_count():
    record = _record(
        final_turn=1,
        attempts=[
            {"execution_ok": True, "latency_s": 2.0},
            {"execution_ok": False, "latency_s": 0.0, "error_code": "llm_error"},
        ],
    )

    assert _final_attempt(record)["execution_ok"] is True
    assert _execution_ok(record) is True


def test_execution_ok_prefers_explicit_final_field():
    record = _record(final_turn=1, attempts=[{"execution_ok": False}])
    record["final"]["execution_ok"] = True
    assert _execution_ok(record) is True


def test_record_latency_sums_multi_turn_and_falls_back_to_final_turn():
    multi = _record(
        final_turn=1,
        attempts=[{"latency_s": 2.0}, {"latency_s": 3.0}],
    )
    assert _record_latency(multi) == 5.0

    single = _record(final_turn=1, attempts=[{"latency_s": 4.0}])
    assert _record_latency(single) == 4.0

    explicit = _record(final_turn=1, attempts=[{"latency_s": 4.0}])
    explicit["latency_s"] = 9.5
    assert _record_latency(explicit) == 9.5

    assert _record_latency({"sample": {}, "attempts": []}) is None


def test_bootstrap_stat_ci_requires_at_least_two_values():
    assert _bootstrap_stat_ci([], stat="mean", resamples=10, seed=42) is None
    assert _bootstrap_stat_ci([1.0], stat="mean", resamples=10, seed=42) is None

    low, high = _bootstrap_stat_ci(
        [1.0, 2.0, 3.0, 4.0], stat="mean", resamples=50, seed=42
    )
    assert low <= 2.5 <= high
