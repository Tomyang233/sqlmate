"""M3 summary.repair 汇总矩阵的口径与边界测试。"""
from __future__ import annotations

from sqlmate.evaluation.results import EvalItem
from sqlmate.evaluation.summary import _repair_stats, summarize


def _meta(
    *,
    triggered: bool = True,
    stop_reason: str = "recovered",
    initial_error_code: str | None = "column_not_found",
    recovered: bool = True,
    ex_repaired: bool = True,
    repair_tokens: dict | None = None,
    repair_latency: float = 0.2,
) -> dict:
    first_tokens = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
    repair_tokens = repair_tokens or {"input_tokens": 8, "output_tokens": 4, "total_tokens": 12}
    return {
        "triggered": triggered,
        "repair_count": 1 if triggered else 0,
        "stop_reason": stop_reason,
        "initial_error_code": initial_error_code,
        "recovered": recovered,
        "ex_repaired": ex_repaired,
        "tokens": {
            "first": first_tokens,
            "repair": repair_tokens if triggered else None,
            "total": {
                "input_tokens": first_tokens["input_tokens"] + (repair_tokens["input_tokens"] if triggered else 0),
                "output_tokens": first_tokens["output_tokens"] + (repair_tokens["output_tokens"] if triggered else 0),
                "total_tokens": first_tokens["total_tokens"] + (repair_tokens["total_tokens"] if triggered else 0),
            },
        },
        "latency_s": {
            "first": 0.1,
            "repair": repair_latency if triggered else 0.0,
            "total": 0.1 + (repair_latency if triggered else 0.0),
        },
    }


def _item(
    item_id: str,
    *,
    ex: bool,
    first_ex: bool,
    category: str = "clear",
    repair: dict | None = None,
) -> EvalItem:
    recovered = bool(repair and repair.get("recovered")) if repair else False
    return EvalItem(
        id=item_id,
        question="q",
        gold_sql="SELECT 1",
        category=category,
        ex=ex,
        execution_ok=ex or recovered,
        attempts=[{"ex": first_ex, "execution_ok": ex or recovered, "error_code": None}],
        repair=repair,
    )


def test_repair_stats_disabled_without_trace():
    stats = _repair_stats([_item("a", ex=True, first_ex=True)])
    assert stats == {"enabled": False}


def test_repair_stats_non_repair_run_mixed_in_is_disabled():
    items = [
        _item("a", ex=True, first_ex=True),
        _item("b", ex=False, first_ex=False),
    ]
    assert summarize(items)["repair"] == {"enabled": False}


def test_repair_stats_counts_triggered_recovered_ex_repaired():
    items = [
        _item("r1", ex=True, first_ex=False, repair=_meta(recovered=True, ex_repaired=True)),
        _item("r2", ex=False, first_ex=False, repair=_meta(recovered=True, ex_repaired=False, stop_reason="recovered")),
        _item("r3", ex=False, first_ex=False, repair=_meta(recovered=False, ex_repaired=False, stop_reason="max_repairs")),
        _item("ok", ex=True, first_ex=True, repair=_meta(triggered=False, stop_reason="not_triggered", recovered=False, ex_repaired=False)),
    ]
    stats = _repair_stats(items)
    assert stats["triggered"] == 3
    assert stats["recovered"] == 2
    assert stats["ex_repaired"] == 1
    assert stats["execution_recovery_rate"] == round(2 / 3, 4)
    assert stats["ex_repair_rate"] == round(1 / 3, 4)


def test_repair_stats_zero_denominator_rates_are_null():
    # 修复 run 但无一触发：分母为 0 的比率必须是 null，不能是 0.0
    items = [_item("ok", ex=True, first_ex=True, repair=_meta(triggered=False, stop_reason="not_triggered", recovered=False, ex_repaired=False))]
    stats = _repair_stats(items)
    assert stats["triggered"] == 0
    assert stats["execution_recovery_rate"] is None
    assert stats["ex_repair_rate"] is None
    assert stats["by_error"] == {}
    assert stats["stop_reasons"] == {}


def test_repair_stats_recovered_but_not_ex_repaired_separates_execution_from_ex():
    items = [
        _item("x", ex=False, first_ex=False, repair=_meta(recovered=True, ex_repaired=False, stop_reason="recovered")),
    ]
    stats = _repair_stats(items)
    assert stats["recovered"] == 1
    assert stats["ex_repaired"] == 0
    assert stats["execution_recovery_rate"] == 1.0
    assert stats["ex_repair_rate"] == 0.0  # 分母非 0，明确 0
    row = stats["by_error"]["column_not_found"]
    assert row["recovered"] == 1
    assert row["ex_repaired"] == 0
    assert row["ex_repair_rate"] == 0.0


def test_repair_stats_by_error_matrix_and_stop_reasons():
    items = [
        _item("a", ex=True, first_ex=False, repair=_meta(initial_error_code="column_not_found", stop_reason="recovered", recovered=True, ex_repaired=True)),
        _item("b", ex=False, first_ex=False, repair=_meta(initial_error_code="column_not_found", stop_reason="max_repairs", recovered=False, ex_repaired=False)),
        _item("c", ex=True, first_ex=False, repair=_meta(initial_error_code="table_not_found", stop_reason="recovered", recovered=True, ex_repaired=True)),
    ]
    stats = _repair_stats(items)
    assert stats["stop_reasons"] == {"max_repairs": 1, "recovered": 2}
    col = stats["by_error"]["column_not_found"]
    assert col["triggered"] == 2
    assert col["recovered"] == 1
    assert col["ex_repaired"] == 1
    assert col["execution_recovery_rate"] == 0.5
    assert col["ex_repair_rate"] == 0.5
    assert col["stop_reasons"] == {"max_repairs": 1, "recovered": 1}
    tbl = stats["by_error"]["table_not_found"]
    assert tbl["triggered"] == 1
    assert tbl["execution_recovery_rate"] == 1.0


def test_repair_stats_insufficient_sample_flags():
    # 触发 3 条 < 10，顶层与各错误行均标记样本不足
    items = [
        _item(f"i{i}", ex=False, first_ex=False, repair=_meta(stop_reason="max_repairs", recovered=False, ex_repaired=False))
        for i in range(3)
    ]
    stats = _repair_stats(items)
    assert stats["insufficient_sample"] is True
    assert stats["by_error"]["column_not_found"]["insufficient_sample"] is True


def test_repair_stats_insufficient_sample_false_at_10():
    items = [
        _item(f"i{i}", ex=False, first_ex=False, repair=_meta(stop_reason="max_repairs", recovered=False, ex_repaired=False))
        for i in range(10)
    ]
    stats = _repair_stats(items)
    assert stats["insufficient_sample"] is False
    assert stats["by_error"]["column_not_found"]["insufficient_sample"] is False


def test_repair_stats_regressed_counts_first_pass_final_fail():
    # 首轮 EX=true、终态 EX=false 计退化（目标 0），且跨全量 repair-run 样本
    items = [
        _item("bad", ex=False, first_ex=True, repair=_meta(triggered=False, stop_reason="not_triggered", recovered=False, ex_repaired=False)),
        _item("good", ex=True, first_ex=True, repair=_meta(triggered=False, stop_reason="not_triggered", recovered=False, ex_repaired=False)),
    ]
    stats = _repair_stats(items)
    assert stats["regressed"] == 1
    assert stats["regressed_ids"] == ["bad"]


def test_repair_stats_edge_slice_separate():
    items = [
        _item("e1", ex=True, first_ex=False, category="edge", repair=_meta(recovered=True, ex_repaired=True)),
        _item("e2", ex=False, first_ex=False, category="edge", repair=_meta(triggered=False, stop_reason="not_triggered", recovered=False, ex_repaired=False)),
        _item("c1", ex=False, first_ex=False, category="clear", repair=_meta(stop_reason="max_repairs", recovered=False, ex_repaired=False)),
    ]
    stats = _repair_stats(items)
    assert stats["edge"]["items"] == 2
    assert stats["edge"]["triggered"] == 1
    assert stats["edge"]["insufficient_sample"] is True


def test_repair_stats_cost_aggregation_first_repair_total():
    items = [
        _item("a", ex=True, first_ex=False, repair=_meta(recovered=True, ex_repaired=True, repair_latency=0.2)),
        _item("b", ex=True, first_ex=False, repair=_meta(recovered=True, ex_repaired=True, repair_latency=0.3)),
        _item("c", ex=True, first_ex=True, repair=_meta(triggered=False, stop_reason="not_triggered", recovered=False, ex_repaired=False)),
    ]
    stats = _repair_stats(items)
    # 3 items：first 各 10/5/15；repair 仅前 2 条各 8/4/12；total 相加
    assert stats["tokens"]["first"] == {"input_tokens": 30, "output_tokens": 15, "total_tokens": 45}
    assert stats["tokens"]["repair"] == {"input_tokens": 16, "output_tokens": 8, "total_tokens": 24}
    assert stats["tokens"]["total"] == {"input_tokens": 46, "output_tokens": 23, "total_tokens": 69}
    assert stats["latency_s"]["first"] == 0.3
    assert stats["latency_s"]["repair"] == 0.5
    assert stats["latency_s"]["total"] == 0.8


def test_repair_stats_cost_ignores_missing_tokens():
    # repair 块 tokens 缺失时不能抛错，也不能把缺失层当成 0 以外的东西
    item = EvalItem(
        id="x", question="q", gold_sql="SELECT 1", category="clear",
        ex=True, execution_ok=True,
        attempts=[{"ex": False, "execution_ok": True, "error_code": None}],
        repair={"triggered": True, "repair_count": 1, "stop_reason": "recovered",
                "initial_error_code": "column_not_found", "recovered": True, "ex_repaired": True},
    )
    stats = _repair_stats([item])
    assert stats["tokens"]["total"] == {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    assert stats["latency_s"]["total"] == 0.0


def test_repair_stats_edge_insufficient_boundary_at_10():
    items = [
        _item(f"e{i}", ex=False, first_ex=False, category="edge",
              repair=_meta(stop_reason="max_repairs", recovered=False, ex_repaired=False))
        for i in range(10)
    ]
    stats = _repair_stats(items)
    assert stats["edge"]["triggered"] == 10
    assert stats["edge"]["insufficient_sample"] is False
    # 9 条仍标记不足（边界的另一侧）
    stats9 = _repair_stats(items[:9])
    assert stats9["edge"]["triggered"] == 9
    assert stats9["edge"]["insufficient_sample"] is True


def test_repair_stats_latency_rounded_to_three_decimals():
    # 0.12345 应四舍五入到 3 位，断言精度防止 round 常数被篡改
    items = [
        _item("a", ex=True, first_ex=False,
              repair=_meta(recovered=True, ex_repaired=True, repair_latency=0.12345)),
    ]
    stats = _repair_stats(items)
    assert stats["latency_s"]["repair"] == 0.123
    assert stats["latency_s"]["total"] == 0.223  # 0.1 + 0.12345 -> 0.223


def test_summarize_exposes_repair_block():
    items = [_item("a", ex=True, first_ex=False, repair=_meta(recovered=True, ex_repaired=True))]
    summary = summarize(items)
    assert "repair" in summary
    assert summary["repair"]["enabled"] is True
    assert summary["repair"]["triggered"] == 1
