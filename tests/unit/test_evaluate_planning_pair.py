import json
import sys

import pytest

from scripts import evaluate_planning_pair as pair
from scripts import evaluate_planning_retest as retest


def test_frozen_plan_uses_exact_dev_and_edge_groups():
    plan = json.loads(pair.PLAN.read_text())
    pair.verify_frozen_inputs(plan)
    assert len(plan["sample_ids"]) == 140
    assert len(plan["edge_ids"]) == 22
    assert set(plan["edge_ids"]) < set(plan["sample_ids"])
    assert plan["planning"]["budget"]["max_revisions"] == plan["repair"]["max_repairs"]


def test_historical_smoke_freeze_preserves_runtime_and_exact_dev_slice():
    from sqlmate.settings import Settings

    plan = retest.effective_smoke_plan()
    base = retest.effective_plan()
    assert plan["dataset"] == {**base["dataset"], "sample_count": 12}
    assert {"clear_008", "ambiguous_007", "edge_008"} <= set(plan["sample_ids"])
    assert plan["edge_ids"] == ["edge_004", "edge_008", "edge_024"]
    settings = Settings(
        _env_file=None, llm_max_retries=plan["model"]["max_retries"],
        llm_timeout=plan["model"]["timeout"], llm_max_tokens=plan["model"]["max_tokens"],
    )
    assert plan["planning"]["runtime"] == pair.read_json(retest.SMOKE_V3)["planning_runtime"]
    with pytest.raises(ValueError, match="Planning 提示词或运行配置与冻结计划不一致"):
        retest.validate_active_config(settings, plan)
    budget = plan["planning"]["budget"]["timeout_s"]
    reserve = plan["planning"]["runtime"]["no_candidate_fallback"]["reserve_fraction"]
    assert budget == 45 and budget * reserve == 15
    assert retest.plan_id(plan) != retest.plan_id(base)


def test_full_freeze_inherits_smoke_and_restores_exact_dev_groups(tmp_path):
    base = retest.effective_plan()
    smoke = retest.effective_smoke_plan()
    full = retest.effective_full_plan()
    assert full["base_smoke_pair_id"] == retest.plan_id(smoke)
    for key in ("planning", "model", "fast_model", "database", "code", "clarify", "repair", "rag", "probe", "failure_policy"):
        assert full[key] == smoke[key]
    for key in ("dataset", "sample_ids", "edge_ids", "reference_gold_sha256"):
        assert full[key] == base[key]
    assert full["gates"] == {**smoke["gates"], "complete_pairing": True}
    assert full["arm_order"] == list(pair.ARMS)
    assert retest.plan_id(full) not in {retest.plan_id(base), retest.plan_id(smoke)}
    (tmp_path / retest.RUN_PLAN_FILENAME).write_text(json.dumps(smoke))
    with pytest.raises(ValueError, match="已有其他复验计划"):
        retest.validate_run_directory(tmp_path, full, retest.plan_id(full))


@pytest.mark.parametrize(("field", "value"), [
    ("base_smoke_pair_id", "changed"),
    ("reference_gold_sha256", "changed"),
    ("edge_count", 21),
    ("gates", {"token_growth": 0.3}),
])
def test_full_freeze_rejects_drift(tmp_path, monkeypatch, field, value):
    source = tmp_path / "full.json"
    source.write_text(json.dumps({**pair.read_json(retest.RETEST_V4), field: value}))
    monkeypatch.setattr(retest, "RETEST_V4", source)
    with pytest.raises(ValueError, match="不一致"):
        retest.effective_full_plan()


def test_probe_route_full_freeze_inherits_dev_and_rejects_source_drift(tmp_path, monkeypatch):
    base = retest.effective_full_plan()
    current = retest.effective_probe_route_full_plan()
    for key in ("dataset", "sample_ids", "edge_ids", "reference_gold_sha256", "arm_order"):
        assert current[key] == base[key]
    assert current["planning"]["runtime"]["probe_routing"]["max_required"] == 3
    assert retest.plan_id(current) != retest.plan_id(base)
    source = tmp_path / "routes.py"
    source.write_text("changed")
    monkeypatch.setattr(retest, "PROBE_ROUTES_SOURCE", source)
    with pytest.raises(ValueError, match="必做探查路由代码与冻结计划不一致"):
        retest.effective_probe_route_full_plan()


def test_probe_route_preflight_requires_frozen_pacing(monkeypatch):
    monkeypatch.setenv(retest.PACING_ENV, "0")
    with pytest.raises(ValueError, match="20 RPM"):
        retest.validate_active_config(pair.Settings(), retest.effective_probe_route_full_plan())


def test_probe_constraint_full_freeze_inherits_dev_and_rejects_source_drift(tmp_path, monkeypatch):
    base = retest.effective_full_plan()
    v5 = retest.effective_probe_route_full_plan()
    current = retest.effective_probe_constraint_full_plan()
    for key in ("dataset", "sample_ids", "edge_ids", "reference_gold_sha256", "arm_order"):
        assert current[key] == base[key]
    assert current["retest_version"] == 6
    assert current["planning"]["runtime"]["probe_constraints"] == "1"
    assert current["planning"]["runtime"]["prompt_sha256"]["system_prompt"] != v5["planning"]["runtime"]["prompt_sha256"]["system_prompt"]
    assert retest.plan_id(current) != retest.plan_id(base)
    assert retest.plan_id(current) != retest.plan_id(v5)
    source = tmp_path / "routes.py"
    source.write_text("changed")
    monkeypatch.setattr(retest, "PROBE_ROUTES_SOURCE", source)
    with pytest.raises(ValueError, match="必做探查路由代码与冻结计划不一致"):
        retest.effective_probe_constraint_full_plan()


def test_probe_constraint_full_preflight_requires_frozen_pacing(monkeypatch):
    monkeypatch.setenv(retest.PACING_ENV, "0")
    with pytest.raises(ValueError, match="20 RPM"):
        retest.validate_active_config(pair.Settings(), retest.effective_probe_constraint_full_plan())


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
                "reason": "submitted" if success else "invalid_action",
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


@pytest.mark.parametrize(("mode", "title", "gate_count"), [
    ("smoke", "Planning v3 双臂 smoke", 8),
    ("full", "Planning v4 dev 140 全量配对", 8),
    ("probe_route_full", "Planning v5 dev 140 全量配对", 9),
])
def test_retest_cli_preflight_probe_resume_and_offline_report(tmp_path, monkeypatch, capsys, mode, title, gate_count):
    from sqlmate.agent.planning.loop import planning_runtime_config
    from sqlmate.settings import Settings

    loader = f"effective_{mode}_plan"
    plan = getattr(retest, loader)()
    monkeypatch.setenv(retest.PACING_ENV, "1")
    settings = Settings(
        _env_file=None, llm_api_key="fixture", llm_model=plan["model"]["name"],
        llm_fast_model=plan["fast_model"], sqlmate_dsn="postgresql://localhost/olist", llm_http_rpm=20,
    )
    plan["planning"]["runtime"] = planning_runtime_config(settings)
    ids = plan["sample_ids"]
    rows = {
        stage: {
            key: record(key, key in plan["edge_ids"], success=True, experimental=stage == pair.ARMS[1])
            for key in ids
        }
        for stage in pair.ARMS
    }
    plan["reference_gold_sha256"] = pair.gold_digest(rows[pair.ARMS[0]])
    pair_id = retest.plan_id(plan)
    run = tmp_path / mode
    monkeypatch.setattr(retest, loader, lambda: plan)
    monkeypatch.setattr(retest, "apply_frozen_fast_model", lambda _: None)
    monkeypatch.setattr(retest, "get_settings", lambda: settings)
    events = []
    monkeypatch.setattr(retest, "check_database", lambda *_: events.append("db"))

    def probe(_):
        events.append("probe")
        raise ValueError("探针失败")

    monkeypatch.setattr(retest, "probe_model", probe)

    def fake_evaluate(dataset, *, stage, planning, planning_pair_id, sample_ids, run_dir, resume, **kwargs):
        events.append((stage, resume))
        assert (run / "model-probe.json").exists()
        assert pair.read_json(run / retest.RUN_PLAN_FILENAME) == plan
        assert dataset == retest.DATASET and sample_ids == ids and planning_pair_id == pair_id
        assert planning is (stage == pair.ARMS[1])
        assert kwargs["expected_planning_runtime"] == (plan["planning"]["runtime"] if planning else None)
        run_dir.mkdir(exist_ok=True)
        meta = retest._build_meta("fixture", dataset, len(ids), stage, "dev", None,
                                  settings=retest.get_settings(), **retest.RUN_OPTIONS)
        meta.update(
            history="completed", planning_pair_id=pair_id, planning_pair_fast_model=plan["fast_model"],
            planning=plan["planning"] if planning else {"enabled": False},
        )
        (run_dir / "run.json").write_text(json.dumps(meta))
        (run_dir / "items.jsonl").write_text("\n".join(map(json.dumps, rows[stage].values())) + "\n")

    monkeypatch.setattr(retest, "evaluate_file", fake_evaluate)
    argv = ["retest", str(run), f"--{mode.replace('_', '-')}"]
    monkeypatch.setattr(sys, "argv", [*argv, "--preflight-only"])
    assert retest.main() == 0
    assert events == [] and not run.exists()
    assert pair_id in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit, match="1"):
        retest.main()
    assert events == ["db", "probe"] and not (run / retest.RUN_PLAN_FILENAME).exists()
    monkeypatch.setattr(retest, "probe_model", lambda _: {"p50_s": 1, "max_s": 2})
    events.clear()
    assert retest.main() == 0
    assert [event for event in events if event != "db"] == [(stage, False) for stage in pair.ARMS]

    items = run / pair.ARMS[1] / "items.jsonl"
    items.write_text("\n".join(items.read_text().splitlines()[:-1]) + "\n")
    events.clear()
    monkeypatch.setattr(sys, "argv", [*argv, "--preflight-only", "--resume"])
    assert retest.main() == 0 and events == []
    monkeypatch.setattr(sys, "argv", argv)
    assert retest.main() == 0
    assert [event for event in events if event != "db"] == [(pair.ARMS[1], True)]

    events.clear()
    monkeypatch.setattr(retest, loader, lambda: pytest.fail("离线报告不读取活动计划"))
    monkeypatch.setattr(sys, "argv", ["retest", str(run), "--report-only"])
    assert retest.main() == 0 and events == []
    assert len((run / "planning-pairs.jsonl").read_text().splitlines()) == len(ids)
    summary = pair.read_json(run / "planning-pair-summary.json")
    assert summary["edge"]["total"] == len(plan["edge_ids"])
    assert len(summary["gates"]) == gate_count and all(summary["gates"].values())
    assert title in (run / "planning-pair-report.md").read_text()

    records = list(map(json.loads, items.read_text().splitlines()))
    records[-1]["gold"]["result_hash"] = "changed"
    intact = items.read_text()
    items.write_text("\n".join(map(json.dumps, records)) + "\n")
    with pytest.raises(SystemExit, match="1"):
        retest.main()
    assert "gold 结果与冻结快照不一致" in capsys.readouterr().err
    items.write_text(intact)

    snapshot = run / retest.RUN_PLAN_FILENAME
    snapshot.write_text(json.dumps({**plan, "probe": {**plan["probe"], "attempts": 4}}))
    with pytest.raises(SystemExit, match="1"):
        retest.main()
    assert "与冻结的 Planning 配置不一致" in capsys.readouterr().err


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


def test_infra_failures_treats_budget_and_tool_timeout_as_pollution():
    submitted = record("clear", False, success=True, experimental=True)
    assert pair.infra_failures({"clear": submitted}) == {}

    for reason, code in (
        ("time_budget", "planning_time_budget"),
        ("tool_timeout", "planning_tool_timeout"),
        ("model_error", "planning_model_error"),
    ):
        item = record("clear", False, success=False, experimental=True)
        item["attempts"][0]["planning"]["terminal"]["reason"] = reason
        item["attempts"][0]["error_code"] = code
        item["final"]["error_code"] = code
        assert pair.infra_failures({"clear": item}) == {"clear": [code, reason]}


@pytest.mark.parametrize(("version", "reason", "valid"), [
    (1, "time_budget", False),
    (2, "time_budget", True),
    (2, "tool_timeout", True),
    (2, "tool_connection_error", False),
    (2, "model_error", False),
])
def test_pair_report_applies_frozen_failure_policy(tmp_path, monkeypatch, version, reason, valid):
    plan = json.loads(pair.PLAN.read_text()) if version == 1 else retest.effective_plan()
    plan["sample_ids"] = ["clear", "edge"]
    plan["edge_ids"] = ["edge"]
    plan["reference_gold_sha256"] = pair.gold_digest({
        key: record(key, key == "edge", success=True, experimental=False)
        for key in plan["sample_ids"]
    })
    pair_id = "test" if version == 1 else retest.plan_id(plan)
    for stage in pair.ARMS:
        experimental = stage == pair.ARMS[1]
        arm = tmp_path / stage
        arm.mkdir()
        meta = {key: plan[key] for key in ("dataset", "model", "clarify", "repair", "database", "code")}
        meta.update(
            stage=stage, history="completed", planning_pair_id=pair_id,
            planning_pair_fast_model=plan["fast_model"],
            planning=plan["planning"] if experimental else {"enabled": False},
        )
        rows = {
            "clear": record("clear", False, success=True, experimental=experimental),
            "edge": record("edge", True, success=True, experimental=experimental),
        }
        if experimental:
            timed_out = rows["clear"]
            timed_out["attempts"][0].update(sql="", ex=False, execution_ok=False)
            timed_out["attempts"][0]["planning"]["terminal"].update(
                reason=reason, selected_step=None, selection="none",
            )
            timed_out["attempts"][0]["error_code"] = f"planning_{reason}"
            timed_out["final"].update(sql="", ex=False, error_code=f"planning_{reason}")
            timed_out["pair_wall_s"] = 45.0
        (arm / "run.json").write_text(json.dumps(meta))
        (arm / "items.jsonl").write_text("\n".join(map(json.dumps, rows.values())))

    if version == 2:
        snapshot = tmp_path / retest.RUN_PLAN_FILENAME
        snapshot.write_text(json.dumps(plan))
        monkeypatch.setattr(retest, "RETEST_V2", tmp_path / "missing-source.json")
        monkeypatch.setattr(sys, "argv", ["retest", str(tmp_path), "--report-only"])
        assert retest.main() == 2  # 全局 EX 回退或运行无效。
        plan["gates"]["token_growth"] = 0.5
        snapshot.write_text(json.dumps(plan))
        with pytest.raises(SystemExit) as error:
            retest.main()
        assert error.value.code == 1  # 合并快照里的继承门槛变了，两臂 ID 已失配。
    else:
        assert pair.report(tmp_path, plan, pair_id) is False
    summary = json.loads((tmp_path / "planning-pair-summary.json").read_text())
    assert summary["valid"] is valid
    invalid = tmp_path / "invalid-run.json"
    if valid:
        assert not invalid.exists()
        assert summary["infra_error_ids"] == []
        assert summary["local_limit_counts"]["planning"] == {reason: 1}
        assert summary["overall"]["regressed"] == 1 and summary["p95_wall_s"] == [10, 45]
    else:
        assert summary["infra_error_ids"] == ["clear"]
        assert json.loads(invalid.read_text())["sample_ids"] == ["clear"]
        assert "运行有效性：无效" in (tmp_path / "planning-pair-report.md").read_text()


@pytest.mark.parametrize("prompt_name", ["_SYSTEM_PROMPT", "order_alias", "qualified_column"])
def test_retest_rejects_prompt_drift_and_refreeze_in_existing_directory(tmp_path, monkeypatch, capsys, prompt_name):
    from sqlmate.agent.planning import loop as planning
    from sqlmate.settings import Settings

    plan = retest.effective_plan()
    settings = Settings(_env_file=None, llm_timeout=plan["model"]["timeout"], llm_max_tokens=plan["model"]["max_tokens"])
    # v2 冻结文件属于回退接入前的版本。用临时计划模拟当前版本已冻结。
    source = pair.read_json(retest.RETEST_V2)
    source["planning_runtime"] = planning.planning_runtime_config(settings)
    new_source = tmp_path / "new-source.json"
    new_source.write_text(json.dumps(source))
    monkeypatch.setattr(retest, "RETEST_V2", new_source)
    plan = retest.effective_plan()
    snapshot = tmp_path / retest.RUN_PLAN_FILENAME
    snapshot.write_text(json.dumps(plan))
    monkeypatch.setattr(sys, "argv", ["retest", str(tmp_path), "--resume"])
    monkeypatch.setattr(retest, "apply_frozen_fast_model", lambda _: None)
    monkeypatch.setattr(retest, "get_settings", lambda: settings)
    monkeypatch.setattr(retest, "check_database", lambda *_: pytest.fail("触发数据库调用"))
    monkeypatch.setattr(retest, "probe_model", lambda *_: pytest.fail("触发模型调用"))
    if prompt_name == "_SYSTEM_PROMPT":
        monkeypatch.setattr(planning, prompt_name, planning._SYSTEM_PROMPT + "\n日期规则变化")
    else:
        hints = planning.COLUMN_NOT_FOUND_HINTS
        monkeypatch.setitem(hints, prompt_name, hints[prompt_name] + "\n修订提示变化")
    with pytest.raises(SystemExit) as error:
        retest.main()
    assert error.value.code == 1
    assert "Planning 提示词或运行配置与冻结计划不一致" in capsys.readouterr().err

    source["planning_runtime"] = planning.planning_runtime_config(settings)
    new_source.write_text(json.dumps(source))
    assert retest.plan_id(retest.effective_plan()) != retest.plan_id(plan)
    with pytest.raises(SystemExit) as error:
        retest.main()
    assert error.value.code == 1
    assert "运行目录已有其他复验计划" in capsys.readouterr().err
    assert pair.read_json(snapshot) == plan


def test_legacy_snapshot_remains_readable_but_cannot_resume_under_v2(tmp_path):
    (tmp_path / retest.RUN_PLAN_FILENAME).write_bytes(retest.RETEST.read_bytes())
    plan, pair_id = retest.report_plan(tmp_path)
    assert pair_id == pair.sha256_file(retest.RETEST)
    assert "failure_policy" not in plan
    current = retest.effective_plan()
    with pytest.raises(ValueError, match="已有其他复验计划"):
        retest.validate_run_directory(tmp_path, current, retest.plan_id(current))


def test_legacy_report_uses_archived_matching_reference(tmp_path):
    archive = tmp_path / "v2-planning-pair"
    archive.mkdir()
    reference = pair.read_json(pair.PLAN)
    reference["dataset"]["sha256"] = "archived-dev"
    archived_plan = archive / "pair-plan.json"
    archived_plan.write_text(json.dumps(reference))
    frozen = pair.read_json(retest.RETEST)
    frozen["dataset"] = reference["dataset"]
    frozen["reference_plan_sha256"] = pair.sha256_file(archived_plan)
    directory = tmp_path / "v2-planning-retest"
    directory.mkdir()
    snapshot = directory / retest.RUN_PLAN_FILENAME
    snapshot.write_text(json.dumps(frozen))

    plan, pair_id = retest.report_plan(directory)
    assert plan["dataset"]["sha256"] == "archived-dev"
    assert pair_id == pair.sha256_file(snapshot)


def test_retest_reruns_incomplete_or_excised_arms():
    from scripts import evaluate_planning_retest as retest

    completed = {"history": "completed"}
    assert retest.needs_rerun(None, 0, 140, False) is True
    assert retest.needs_rerun(completed, 140, 140, False) is False
    assert retest.needs_rerun(completed, 129, 140, False) is True
    assert retest.needs_rerun(completed, 140, 140, True) is True
    assert retest.needs_rerun({"history": "failed"}, 140, 140, False) is True


def test_retest_archives_contaminated_rows(tmp_path):
    from scripts import evaluate_planning_retest as retest

    arm = tmp_path / "v2-planning"
    arm.mkdir()
    rows = [
        record("clear", False, success=False, experimental=True),
        record("edge", True, success=True, experimental=True),
    ]
    (arm / "items.jsonl").write_text("\n".join(map(json.dumps, rows)) + "\n")

    retest.archive_contaminated(tmp_path, "v2-planning", arm, {"clear": ["time_budget"]})

    kept = [json.loads(line)["sample"]["id"] for line in (arm / "items.jsonl").read_text().splitlines()]
    moved = [json.loads(line)["sample"]["id"] for line in (tmp_path / "contaminated-items.jsonl").read_text().splitlines()]
    assert kept == ["edge"] and moved == ["clear"]
    assert json.loads((tmp_path / "invalid-run.json").read_text())["stage"] == "v2-planning"


def test_retest_probe_rejects_failing_gateway(monkeypatch):
    from scripts import evaluate_planning_retest as retest
    from sqlmate.settings import Settings

    class Broken:
        def invoke(self, _messages):
            raise TimeoutError("gateway stalled")

    monkeypatch.setattr(retest, "create_chat_model", lambda **_: Broken())
    with pytest.raises(ValueError, match="模型连通性探针失败"):
        retest.probe_model(Settings(_env_file=None))


def test_trace_requires_selected_candidate_identity():
    row = record("edge", True, success=True, experimental=True)
    row["attempts"][0]["planning"]["steps"][0]["candidate_sql"] = "SELECT 2"
    with pytest.raises(ValueError, match="终态 SQL"):
        pair.trace_cost(row)


@pytest.mark.parametrize(("submit_step", "model_steps", "error"), [
    (2, 1, None),
    (3, 1, "规划步骤不连续"),
    (2, 2, "模型决策轨迹与累计预算不一致"),
])
def test_trace_counts_required_probe_as_tool_but_not_model_decision(submit_step, model_steps, error):
    row = record("edge", True, success=True, experimental=True)
    trace = row["attempts"][0]["planning"]
    trace["steps"][0]["step"] = submit_step
    trace["steps"].insert(0, {
        "step": 1, "action": "tool", "source": "required_probe",
        "tool": {"name": "sample_values", "dispatched": True},
    })
    trace["terminal"]["selected_step"] = submit_step
    trace["terminal"]["budget"].update(steps=model_steps, tool_calls=2)
    if error:
        with pytest.raises(ValueError, match=error):
            pair.trace_cost(row)
    else:
        cost = pair.trace_cost(row)
        assert (cost["steps"], cost["tool_calls"]) == (1, 2)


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


@pytest.mark.parametrize("lose_clear_execution", [False, True])
def test_non_decrease_execution_gates(tmp_path, lose_clear_execution):
    plan = json.loads(pair.PLAN.read_text())
    plan["sample_ids"] = ["clear", "edge"]
    plan["edge_ids"] = ["edge"]
    plan["gates"] = {
        "edge_execution": "non_decrease", "overall_execution": "non_decrease",
        "overall_ex": "non_decrease", "edge_ex": "non_decrease",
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
        if lose_clear_execution:
            clear = record("clear", False, success=not experimental, experimental=experimental)
            clear["final"]["ex"] = clear["attempts"][0]["ex"] = False
            items["clear"] = clear
        plan["reference_gold_sha256"] = pair.gold_digest(items)
        (arm / "run.json").write_text(json.dumps(meta))
        (arm / "items.jsonl").write_text("\n".join(map(json.dumps, items.values())))
    assert pair.report(tmp_path, plan, "test") is (not lose_clear_execution)
    summary = json.loads((tmp_path / "planning-pair-summary.json").read_text())
    assert summary["gates"]["edge 执行成功率不退"] is True
    assert summary["gates"]["edge EX 不退"] is True
    assert summary["gates"]["总体 EX 不退"] is True
    assert summary["gates"]["总体执行成功率不退"] is (not lose_clear_execution)

