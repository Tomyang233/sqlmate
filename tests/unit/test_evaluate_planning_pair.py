import json

import pytest

from scripts import evaluate_planning_pair as pair


def test_frozen_plan_uses_exact_dev_and_edge_groups():
    plan = json.loads(pair.PLAN.read_text())
    pair.verify_frozen_inputs(plan)
    assert len(plan["sample_ids"]) == 140
    assert len(plan["edge_ids"]) == 22
    assert set(plan["edge_ids"]) < set(plan["sample_ids"])
    assert plan["planning"]["budget"]["max_revisions"] == plan["repair"]["max_repairs"]


def record(key, edge, *, success, experimental):
    sql = "SELECT 1" if success else ""
    attempt = {
        "attempt": 1, "execution_ok": success, "ex": success, "sql": sql,
        "tokens": {"total_tokens": 100},
    }
    if experimental:
        attempt["planning"] = {
            "version": 1,
            "steps": [{"step": 1, "candidate_sql": sql, "tool": {"dispatched": True}}],
            "terminal": {
                "selected_step": 1 if success else None,
                "selection": "submitted" if success else "none",
                "reason": "submitted" if success else "tool_timeout",
                "budget": {"steps": 1, "tool_calls": 1, "total_tokens": 100, "token_usage_missing": False},
            },
        }
    return {
        "sample": {"id": key, "split": "dev", "category": "edge" if edge else "clear"},
        "gold": {"result_hash": "fixture"},
        "attempts": [attempt],
        "final": {"sql": sql, "ex": success, "attempt_count": 1, "error_code": None},
        "clarify": {"final_turn": 1, "detection": {"calls": 0}, "terminated_reason": "no_clarify"},
        "repair": {"stop_reason": "not_triggered"} if not experimental else None,
        "pair_wall_s": 10,
    }


def test_pair_report_and_snapshot_guard(tmp_path):
    plan = json.loads(pair.PLAN.read_text())
    plan["sample_ids"] = ["clear", "edge"]
    plan["edge_ids"] = ["edge"]
    for stage in pair.ARMS:
        experimental = stage == pair.ARMS[1]
        arm = tmp_path / stage
        arm.mkdir()
        meta = {key: plan[key] for key in ("dataset", "model", "clarify", "repair", "database", "code")}
        meta.update(
            stage=stage, history="completed", planning_pair_id="test",
            planning_pair_fast_model=plan["fast_model"],
            planning=plan["planning"] if experimental else {"enabled": False},
        )
        rows = {
            "clear": record("clear", False, success=True, experimental=experimental),
            "edge": record("edge", True, success=experimental, experimental=experimental),
        }
        plan["reference_gold_sha256"] = pair.gold_digest(rows)
        (arm / "run.json").write_text(json.dumps(meta))
        (arm / "items.jsonl").write_text("\n".join(map(json.dumps, rows.values())))
    assert pair.report(tmp_path, plan, "test")
    summary = json.loads((tmp_path / "planning-pair-summary.json").read_text())
    assert summary["edge"]["control"]["execution_rate"] == 0
    assert summary["edge"]["planning"]["execution_rate"] == 1
    assert summary["overall"]["fixed"] == 1
    assert summary["tokens"] == [200, 200]
    assert summary["p95_wall_s"] == [10, 10]
    assert summary["steps"] == 2 and summary["tool_calls"] == 2

    plan["reference_gold_sha256"] = "different"
    with pytest.raises(ValueError, match="gold 结果"):
        pair.report(tmp_path, plan, "test")


def test_trace_requires_selected_candidate_identity():
    row = record("edge", True, success=True, experimental=True)
    row["attempts"][0]["planning"]["steps"][0]["candidate_sql"] = "SELECT 2"
    with pytest.raises(ValueError, match="终态 SQL"):
        pair.trace_cost(row)


def test_pair_applies_frozen_fast_model_to_both_settings_readers(monkeypatch, capsys):
    from sqlmate.settings import get_settings

    monkeypatch.setenv("LLM_FAST_MODEL", "local-fast-model")
    monkeypatch.setenv("llm_fast_model", "local-fast-model")
    get_settings.cache_clear()
    try:
        assert get_settings().model_for("fast") == "local-fast-model"
        pair.apply_frozen_fast_model({"fast_model": "frozen-fast-model"})
        assert get_settings().model_for("fast") == "frozen-fast-model"
        assert pair.Settings(_env_file=None).model_for("fast") == "frozen-fast-model"
        assert "仅当前进程" in capsys.readouterr().out
    finally:
        get_settings.cache_clear()


def test_retest_gates_translate_without_touching_sample_freeze():
    from scripts import evaluate_planning_retest as retest

    reference = json.loads(pair.PLAN.read_text())
    plan = retest.merged_plan(json.loads(retest.RETEST.read_text()), reference)
    assert plan["sample_ids"] == reference["sample_ids"]
    assert plan["gates"] == {
        "edge_execution": "non_decrease", "overall_ex": "non_decrease", "edge_ex": "non_decrease",
        "token_growth": 0.2, "p95_wall_growth": 0.25, "complete_usage": True, "no_model_errors": True,
    }


@pytest.mark.parametrize(("field", "mutation"), [
    ("dataset", {"sample_count": 139}),
    ("planning", {"budget": {"max_steps": 9}}),
    ("gates", {"edge_execution_control_pass_to_planning_fail_max": 1}),
    ("gates", {"edge_ex_non_decrease": False}),
])
def test_retest_rejects_inputs_outside_the_frozen_semantics(field, mutation):
    from scripts import evaluate_planning_retest as retest

    reference = json.loads(pair.PLAN.read_text())
    frozen = json.loads(retest.RETEST.read_text())
    frozen[field] = {**frozen[field], **mutation}
    with pytest.raises(ValueError):
        retest.merged_plan(frozen, reference)


def test_non_decrease_edge_gate_accepts_equal_execution(tmp_path):
    plan = json.loads(pair.PLAN.read_text())
    plan["sample_ids"] = ["clear", "edge"]
    plan["edge_ids"] = ["edge"]
    plan["gates"] = {
        "edge_execution": "non_decrease", "overall_ex": "non_decrease", "edge_ex": "non_decrease",
        "token_growth": 0.2, "p95_wall_growth": 0.25, "complete_usage": True, "no_model_errors": True,
    }
    rows = {
        "clear": record("clear", False, success=True, experimental=True),
        "edge": record("edge", True, success=True, experimental=True),
    }
    for stage in pair.ARMS:
        experimental = stage == pair.ARMS[1]
        arm = tmp_path / stage
        arm.mkdir()
        meta = {key: plan[key] for key in ("dataset", "model", "clarify", "repair", "database", "code")}
        meta.update(
            stage=stage, history="completed", planning_pair_id="test",
            planning_pair_fast_model=plan["fast_model"],
            planning=plan["planning"] if experimental else {"enabled": False},
        )
        items = {
            key: row if experimental else {**row, "attempts": [
                {k: v for k, v in row["attempts"][0].items() if k != "planning"},
            ], "repair": {"stop_reason": "not_triggered"}}
            for key, row in rows.items()
        }
        plan["reference_gold_sha256"] = pair.gold_digest(items)
        (arm / "run.json").write_text(json.dumps(meta))
        (arm / "items.jsonl").write_text("\n".join(map(json.dumps, items.values())))
    assert pair.report(tmp_path, plan, "test")
    summary = json.loads((tmp_path / "planning-pair-summary.json").read_text())
    assert summary["gates"]["edge 执行成功率不退"] is True
    assert summary["gates"]["edge EX 不退"] is True

