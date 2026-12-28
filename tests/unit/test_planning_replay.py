import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from sqlmate.agent.planning import loop as planning
from sqlmate.agent.planning import fallback as planning_fallback
from sqlmate.agent.clarify import loop
from sqlmate.agent.clarify.detect import DetectionResult
from sqlmate.evaluation import runner
from sqlmate.evaluation.artifacts import RunRecorder
from sqlmate.evaluation.clarify import clarify_eval
from sqlmate.evaluation.dataset.dataset import Ambiguity, EvalSample
from sqlmate.evaluation.planning_replay import main, replay_item, replay_run
from sqlmate.evaluation.records import item_from_record
from sqlmate.evaluation.summary import summarize
from sqlmate.execution import sandbox
from sqlmate.settings import Settings, get_settings


@pytest.fixture
def recorded_run(tmp_path, monkeypatch):
    good = sandbox.SandboxResult(ok=True, columns=["n"], rows=[(1,)], row_count=1, column_type_oids=[23])
    first = EvalSample(
        id="clear_001", question="订单数", gold_sql="SELECT 100",
        category="clear", difficulty="simple", split="dev",
    )
    second = replace(
        first, id="ambiguous_001", question="金额", category="ambiguous",
        ambiguity=Ambiguity("sales_amount", "商品金额，不含运费", ("SELECT 1", "SELECT 2")),
    )
    candidate = "SELECT 'postgresql://hidden-user:pwd-hidden@host/olist'"
    actions = [
        {"action": "tool", "name": "sample_values", "arguments": {"table": "customers", "column": "customer_state"}},
        {"action": "tool", "name": "try_sql", "arguments": {"sql": candidate}},
        {"action": "tool", "name": "try_sql", "arguments": {"sql": "SELECT 1"}},
        {"action": "tool", "name": "inspect_shape", "arguments": {}},
        {"action": "submit", "sql": "SELECT 1"},
        {"action": "tool", "name": "try_sql", "arguments": {"sql": "SELECT 10"}},
        {"action": "clarify", "slot": "sales_amount"},
        {"action": "submit", "sql": "SELECT 11"},
    ]
    gateway = Mock(invoke=Mock(side_effect=[
        SimpleNamespace(
            content=json.dumps(action),
            usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
        ) for action in actions
    ]))
    db = Mock(side_effect=[
        sandbox.SandboxResult(ok=True, rows=[("sample-value-not-for-artifacts",)], row_count=1),
        sandbox.SandboxResult(ok=False, error_code="column_not_found", error_message="raw-pg-secret"),
        good, good,
        sandbox.SandboxResult(ok=False, error_code="timeout", error_message="raw-pg-secret"),
    ])
    monkeypatch.setattr(planning, "create_chat_model", lambda **_: gateway)
    monkeypatch.setattr(planning_fallback, "create_chat_model", lambda **_: Mock(invoke=Mock(side_effect=TimeoutError)))
    monkeypatch.setattr(sandbox, "execute_sql", db)
    gold = Mock(return_value=good)
    monkeypatch.setattr(clarify_eval, "execute_sql", gold)
    monkeypatch.setattr(loop, "detect_ambiguity", lambda *a, **kw: DetectionResult(slot=None))
    monkeypatch.setattr(runner, "load_samples", lambda _: [first, second])
    monkeypatch.setattr(runner, "create_chat_model", lambda **_: Mock())
    dataset = tmp_path / "samples.json"
    dataset.write_text("[]", encoding="utf-8")
    run_dir = tmp_path / "planning"
    items = runner.evaluate_file(dataset, clarify=True, repair=True, planning=True, run_dir=run_dir, stage="v2-planning", save=True)
    assert gold.call_count == 1
    return run_dir, dataset, [first, second], items, db


def test_run_records_success_and_clarification_fallback(recorded_run, capsys):
    path, _, _, items, db = recorded_run
    content = (path / "items.jsonl").read_text()
    rows = list(replay_run(path))
    assert rows[0]["planning"] == {
        "enabled": True, "tool_contract_version": "1", "trace_version": 1,
        "budget": planning.PlanningLimits().model_dump(),
        "runtime": planning.planning_runtime_config(get_settings()),
    }
    success, fallback = rows[1:]
    assert success["final_turn"] == 1 and success["final_ex"]
    trace = success["turns"][0]["planning"]
    assert [step["step"] for step in trace["steps"]] == [1, 2, 3, 4, 5]
    assert [step["status"] for step in trace["steps"]] == ["ok", "database_error", "ok", "ok", "reused"]
    assert trace["steps"][0]["tool"]["summary"]["sample_count"] == 1
    assert trace["steps"][1]["tool"]["error_code"] == "column_not_found"
    assert trace["steps"][1]["candidate_sql"] == "SELECT 'postgresql://***@host/olist'"
    assert trace["steps"][2]["candidate_sql"] == "SELECT 1"
    assert trace["steps"][4]["candidate_step"] == trace["terminal"]["selected_step"] == 3
    assert trace["terminal"]["budget"]["tool_calls"] == 4
    assert trace["terminal"]["budget"]["total_tokens"] == 600
    assert trace["terminal"]["budget"]["revisions"] == 1
    assert all(step["elapsed_s"] >= 0 for step in trace["steps"])

    assert fallback["final_turn"] == 1 and fallback["final_sql"] == "SELECT 10"
    assert [turn["selected"] for turn in fallback["turns"]] == [True, False]
    first_trace, last_trace = [turn["planning"] for turn in fallback["turns"]]
    assert first_trace["terminal"]["selection"] == "clarification_baseline"
    assert last_trace["terminal"]["reason"] == "tool_timeout"
    assert last_trace["steps"][0]["candidate_sql"] == "SELECT 11"
    assert last_trace["terminal"]["budget"]["steps"] == 3
    assert last_trace["terminal"]["budget"]["total_tokens"] == 360
    assert db.call_count == 5
    for secret in ("hidden-user", "pwd-hidden", "raw-pg-secret", "sample-value-not-for-artifacts"):
        assert secret not in content
    records = [json.loads(line) for line in content.splitlines()]
    assert summarize([item_from_record(record) for record in records]) == summarize(items)

    capsys.readouterr()
    assert main([str(path), "--sample-id", "ambiguous_001"]) == 0
    assert json.loads(capsys.readouterr().out)["final_sql"] == "SELECT 10"


def test_planning_metadata_is_checked_on_resume(recorded_run):
    path, dataset, samples, _, _ = recorded_run
    meta = json.loads((path / "run.json").read_text())["planning"]
    kwargs = {
        "dataset_path": dataset, "samples": samples, "run_dir": path, "resume": True,
        "clarify": True, "repair": True, "stage": "v2-planning", "split": "dev",
    }
    with pytest.raises(ValueError, match="规划开关"):
        RunRecorder.create(**kwargs)
    with pytest.raises(ValueError, match="规划开关"):
        RunRecorder.create(**kwargs, planning={**meta, "tool_contract_version": "invalid"})
    altered = {**meta, "budget": {**meta["budget"], "max_steps": 1}}
    with pytest.raises(ValueError, match="规划开关"):
        RunRecorder.create(**kwargs, planning=altered)
    resumed = RunRecorder.create(**kwargs, planning=meta)
    assert len(resumed.records) == 2


def test_legacy_artifacts_preserve_final_turn_and_summary(recorded_run, tmp_path):
    path, dataset, samples, _, _ = recorded_run
    original = [json.loads(line) for line in (path / "items.jsonl").read_text().splitlines()]
    legacy = deepcopy(original)
    for row in legacy:
        for attempt in [*row["attempts"], row["first_attempt"]]:
            attempt.pop("planning")
    assert summarize([item_from_record(row) for row in legacy]) == summarize([
        item_from_record(row) for row in original
    ])
    assert replay_item(legacy[1])["final_turn"] == 1
    assert replay_item(legacy[1])["turns"][0]["planning"] is None

    visitor = RunRecorder.create(
        dataset_path=dataset, samples=samples, run_dir=tmp_path / "legacy",
        clarify=True, settings=Settings(_env_file=None),
    )
    assert visitor.meta["planning"] == {"enabled": False}
    visitor.meta.pop("planning")
    (visitor.run_dir / "run.json").write_text(json.dumps(visitor.meta))
    visitor.record_item(legacy[1])
    assert list(replay_run(visitor.run_dir))[0]["planning"] == {"enabled": False}
    resumed = RunRecorder.create(
        dataset_path=dataset, samples=samples, run_dir=visitor.run_dir, clarify=True, resume=True,
    )
    assert resumed.records == [legacy[1]]
