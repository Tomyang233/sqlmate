import json

import pytest

from sqlmate.agent.business_semantics import (
    BUSINESS_SEMANTICS_VERSION,
    business_semantics_hash,
)
from sqlmate.agent.clarify.protocol import clarification_protocol_hash
from sqlmate.agent.repair.protocol import REPAIR_LOOP_VERSION, repair_prompt_hash
from sqlmate.evaluation.artifacts import RunRecorder, result_hash
from sqlmate.evaluation.clarify.clarify_oracle import intent_mapping_hash
from sqlmate.evaluation.dataset.dataset import EvalSample
from sqlmate.settings import Settings


def _settings() -> Settings:
    return Settings(_env_file=None, llm_model="test-model")


def _samples() -> list[EvalSample]:
    return [
        EvalSample(
            id="clear_001",
            question="订单数",
            gold_sql="SELECT 1",
            category="clear",
            difficulty="simple",
            tables=("orders",),
            operators=("count",),
            split="dev",
        )
    ]


def _record(ex: bool = True) -> dict:
    return {
        "schema_version": 1,
        "index": 1,
        "sample": {
            "id": "clear_001",
            "question": "订单数",
            "category": "clear",
            "difficulty": "simple",
            "split": "dev",
            "tables": ["orders"],
            "operators": ["count"],
        },
        "gold": {"sql": "SELECT 1", "result_hash": "abc", "row_count": 1, "truncated": False},
        "attempts": [
            {"attempt": 1, "sql": "SELECT 1", "execution_ok": True, "ex": ex, "error_code": None}
        ],
        "final": {"sql": "SELECT 1", "ex": ex, "attempt_count": 1, "error_code": None},
        "attribution": {"label": None, "detail": "", "source": None},
    }


def test_result_hash_ignores_row_order():
    assert result_hash(["n"], [(1,), (2,)]) == result_hash(["n"], [(2,), (1,)])
    assert result_hash(["n"], [(1,), (2,)]) != result_hash(["n"], [(1,), (3,)])


def test_settings_artifact_defaults():
    settings = Settings(_env_file=None)
    assert settings.artifacts_dir.name == "runs"
    assert settings.save_artifacts is True
    assert settings.llm_enable_thinking is False


def test_run_recorder_uses_settings_artifacts_dir(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")
    settings = Settings(
        _env_file=None,
        llm_model="test-model",
        artifacts_dir=tmp_path / "runs",
        llm_enable_thinking=True,
    )

    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        settings=settings,
    )

    assert recorder.run_dir.parent == tmp_path / "runs"
    meta = json.loads((recorder.run_dir / "run.json").read_text(encoding="utf-8"))
    assert meta["model"]["enable_thinking"] is True
    assert meta["model"]["base_url"] == "aigw.dlut.edu.cn"


def test_run_recorder_refuses_existing_items_without_resume(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")
    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "runs",
        settings=_settings(),
    )
    recorder.items_path.write_text("", encoding="utf-8")

    with pytest.raises(ValueError, match="已有 items.jsonl"):
        RunRecorder.create(
            dataset_path=dataset,
            samples=_samples(),
            run_dir=recorder.run_dir,
            settings=_settings(),
        )


def test_resume_rejects_missing_run_json(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")
    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "runs",
        settings=_settings(),
    )
    (recorder.run_dir / "run.json").unlink()

    with pytest.raises(ValueError, match="缺少 run.json"):
        RunRecorder.create(
            dataset_path=dataset,
            samples=_samples(),
            run_dir=recorder.run_dir,
            resume=True,
            settings=_settings(),
        )


def test_resume_rejects_stage_mismatch(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")
    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        stage="m0",
        root=tmp_path / "runs",
        settings=_settings(),
    )

    with pytest.raises(ValueError, match="stage"):
        RunRecorder.create(
            dataset_path=dataset,
            samples=_samples(),
            stage="m1",
            run_dir=recorder.run_dir,
            resume=True,
            settings=_settings(),
        )


def test_resume_keeps_matching_business_semantics_run(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")
    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        stage="m1",
        root=tmp_path / "runs",
        settings=_settings(),
        business_semantics=True,
    )

    resumed = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        stage="m1",
        run_dir=recorder.run_dir,
        resume=True,
        settings=_settings(),
        business_semantics=True,
    )

    assert resumed.meta["code"]["business_semantics_hash"] == business_semantics_hash()


def test_run_recorder_writes_all_artifacts(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")

    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        stage="m0",
        split="dev",
        root=tmp_path / "runs",
        settings=_settings(),
    )
    recorder.record_item(_record(ex=True))
    recorder.finish(
        {
            "total": 1,
            "ex": 1,
            "tokens": {
                "input_tokens": 10,
                "output_tokens": 2,
                "total_tokens": 12,
                "items": 1,
            },
        }
    )

    run_dir = recorder.run_dir
    meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert meta["history"] == "completed"
    assert meta["stage"] == "m0"
    assert meta["model"]["name"] == "test-model"
    assert meta["dataset"]["sha256"]
    assert meta["model"].get("api_key") is None
    assert meta["usage"] == {
        "input_tokens": 10,
        "output_tokens": 2,
        "total_tokens": 12,
    }

    items = (run_dir / "items.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(items) == 1
    assert json.loads(items[0])["schema_version"] == 1

    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["run_id"] == meta["run_id"]
    assert "无失败样本" in (run_dir / "failures.md").read_text(encoding="utf-8")


def test_run_recorder_records_business_semantics_hash_only_when_enabled(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")

    enabled = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "enabled",
        settings=_settings(),
        business_semantics=True,
    )
    disabled = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "disabled",
        settings=_settings(),
    )

    enabled_meta = json.loads((enabled.run_dir / "run.json").read_text(encoding="utf-8"))
    disabled_meta = json.loads((disabled.run_dir / "run.json").read_text(encoding="utf-8"))
    assert enabled_meta["code"]["business_semantics_hash"] == business_semantics_hash()
    assert enabled_meta["code"]["business_semantics_version"] == BUSINESS_SEMANTICS_VERSION
    assert disabled_meta["code"]["business_semantics_hash"] is None
    assert disabled_meta["code"]["business_semantics_version"] is None


def test_resume_rejects_changed_business_semantics_switch(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")
    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        split="dev",
        stage="m1",
        root=tmp_path / "runs",
        settings=_settings(),
    )

    with pytest.raises(ValueError, match="业务口径开关"):
        RunRecorder.create(
            dataset_path=dataset,
            samples=_samples(),
            split="dev",
            stage="m1",
            run_dir=recorder.run_dir,
            resume=True,
            business_semantics=True,
            settings=_settings(),
        )


def test_run_id_includes_stage_split_and_sample_count(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")

    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        stage="m0",
        split="dev",
        root=tmp_path / "runs",
        settings=_settings(),
    )

    parts = recorder.run_dir.name.split("_")
    assert parts[1] == "m0"
    assert parts[2] == "dev1"
    assert parts[3] == "test-model"
    assert len(parts[4]) == 6


def test_run_id_uses_all_when_split_missing(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")

    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "runs",
        settings=_settings(),
    )

    assert "_diag_all1_" in recorder.run_dir.name


def test_run_index_lists_completed_run(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")

    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        stage="m0",
        split="dev",
        root=tmp_path / "runs",
        settings=_settings(),
    )
    recorder.finish(
        {"total": 1, "ex": 1, "ex_rate": 1.0, "execution_rate": 1.0}
    )

    index = (tmp_path / "runs" / "index.md").read_text(encoding="utf-8")
    assert recorder.meta["run_id"] in index
    assert "| m0 | dev | 1 | test-model | 100.00% | 100.00% | completed |" in index


def test_run_index_replaces_row_on_resume_and_marks_failure(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")

    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        stage="m0",
        split="dev",
        root=tmp_path / "runs",
        settings=_settings(),
    )
    recorder.finish({"total": 1, "ex": 1, "ex_rate": 1.0, "execution_rate": 1.0})
    recorder.fail(RuntimeError("boom"))

    index = (tmp_path / "runs" / "index.md").read_text(encoding="utf-8")
    assert index.count(recorder.meta["run_id"]) == 1
    assert "| failed |" in index


def test_run_recorder_keeps_usage_none_without_tokens(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")

    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "runs",
        settings=_settings(),
    )
    recorder.finish(
        {
            "total": 0,
            "ex": 0,
            "tokens": {
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "items": 0,
            },
        }
    )

    meta = json.loads((recorder.run_dir / "run.json").read_text(encoding="utf-8"))
    assert meta["usage"] == {
        "input_tokens": None,
        "output_tokens": None,
        "total_tokens": None,
    }


def test_run_recorder_records_failure_and_failed_status(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")

    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "runs",
        settings=_settings(),
    )
    recorder.record_item(_record(ex=False))
    recorder.finish({"total": 1, "ex": 0})

    failures = (recorder.run_dir / "failures.md").read_text(encoding="utf-8")
    assert "unattributed (1)" in failures
    assert "clear_001" in failures

    recorder.fail(RuntimeError("boom"))
    meta = json.loads((recorder.run_dir / "run.json").read_text(encoding="utf-8"))
    assert meta["history"] == "failed"
    assert "RuntimeError: boom" in meta["error"]


def test_run_recorder_failures_md_shows_attribution_evidence(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")

    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "runs",
        settings=_settings(),
    )
    record = _record(ex=False)
    record["final"]["failure_type"] = "semantic"
    record["attribution"] = {
        "label": "wrong_table",
        "failure_type": "semantic",
        "source": "rule",
        "detail": "gold 涉及表 ['orders']，预测涉及表 ['customers']",
        "evidence": {
            "compare_reason": "结果集内容不一致",
            "tables": {"gold": ["orders"], "pred": ["customers"]},
        },
    }
    recorder.record_item(record)
    recorder.finish({"total": 1, "ex": 0})

    failures = (recorder.run_dir / "failures.md").read_text(encoding="utf-8")
    assert "wrong_table (1)" in failures
    assert "- failure_type: semantic" in failures
    assert "- attribution: gold 涉及表" in failures
    assert '"pred": ["customers"]' in failures


def test_run_recorder_failures_md_uses_first_attempt(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")

    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "runs",
        settings=_settings(),
    )
    record = _record(ex=False)
    first_attribution = {
        "label": "wrong_table",
        "failure_type": "semantic",
        "source": "rule",
        "detail": "首轮选错表",
        "evidence": {},
    }
    record["attempts"] = [
        {
            "attempt": 1,
            "sql": "SELECT 1",
            "execution_ok": True,
            "ex": False,
            "error_code": None,
            "attribution": first_attribution,
        },
        {
            "attempt": 2,
            "sql": "SELECT nope",
            "execution_ok": False,
            "ex": False,
            "error_code": "column_not_found",
            "attribution": {
                "label": "column_not_found",
                "failure_type": "execution",
                "source": "sandbox",
                "detail": "终态执行失败",
                "evidence": {},
            },
        },
    ]
    record["first_attempt"] = record["attempts"][0]
    record["attribution"] = first_attribution
    record["final"] = {
        "sql": "SELECT nope",
        "ex": False,
        "attempt_count": 2,
        "error_code": "column_not_found",
        "failure_type": "execution",
    }
    recorder.record_item(record)
    recorder.finish({"total": 1, "ex": 0})

    failures = (recorder.run_dir / "failures.md").read_text(encoding="utf-8")
    assert "wrong_table (1)" in failures
    assert "- failure_type: semantic" in failures
    assert "- final_error: column_not_found" in failures


def test_run_recorder_failures_md_shows_gold_semantics(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")

    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "runs",
        settings=_settings(),
    )
    record = _record(ex=False)
    record["sample"]["semantics"] = [
        {"dimension": "amount_basis", "assumption": "金额取 payment_value，不含运费"}
    ]
    record["sample"]["expected_error"] = "column_not_found"
    record["final"]["expected_error_hit"] = False
    recorder.record_item(record)
    recorder.finish({"total": 1, "ex": 0})

    failures = (recorder.run_dir / "failures.md").read_text(encoding="utf-8")
    assert "- gold_semantics:" in failures
    assert "[amount_basis] 金额取 payment_value，不含运费" in failures
    assert "- expected_error: column_not_found" in failures
    assert "- expected_error_hit: False" in failures


# ---------------------------------------------------------------------------
# 4.3.3 run.json clarify 配置块与续跑校验
# ---------------------------------------------------------------------------

def test_run_meta_clarify_disabled_by_default(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")
    recorder = RunRecorder.create(
        dataset_path=dataset, samples=_samples(), root=tmp_path / "runs", settings=_settings()
    )
    meta = json.loads((recorder.run_dir / "run.json").read_text(encoding="utf-8"))

    clarify = meta["clarify"]
    assert clarify["enabled"] is False
    assert clarify["max_turns"] is None
    for key in (
        "loop_version",
        "eval_version",
        "simulator_version",
        "protocol_version",
        "protocol_hash",
        "intent_mapping_version",
        "intent_mapping_hash",
    ):
        assert clarify[key] is None, key


def test_run_meta_clarify_enabled_locks_versions_and_hashes(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")
    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "runs",
        settings=_settings(),
        clarify=True,
        max_turns=2,
    )
    meta = json.loads((recorder.run_dir / "run.json").read_text(encoding="utf-8"))

    clarify = meta["clarify"]
    assert clarify["enabled"] is True
    assert clarify["max_turns"] == 2
    assert clarify["protocol_hash"] == clarification_protocol_hash()
    assert clarify["intent_mapping_hash"] == intent_mapping_hash()
    assert clarify["protocol_version"]
    assert clarify["intent_mapping_version"]
    assert clarify["loop_version"] == "v2"
    assert clarify["eval_version"] == "v2"
    assert clarify["simulator_version"] == "v2"


def test_resume_keeps_matching_clarify_run(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")
    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "runs",
        settings=_settings(),
        clarify=True,
    )

    resumed = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        run_dir=recorder.run_dir,
        resume=True,
        settings=_settings(),
        clarify=True,
    )
    assert resumed.meta["clarify"]["enabled"] is True


def test_resume_rejects_clarify_switch_change(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")
    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "runs",
        settings=_settings(),
    )  # clarify=False

    with pytest.raises(ValueError, match="澄清开关"):
        RunRecorder.create(
            dataset_path=dataset,
            samples=_samples(),
            run_dir=recorder.run_dir,
            resume=True,
            settings=_settings(),
            clarify=True,
        )


def test_resume_rejects_clarify_max_turns_change(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")
    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "runs",
        settings=_settings(),
        clarify=True,
        max_turns=2,
    )

    with pytest.raises(ValueError, match="max_turns"):
        RunRecorder.create(
            dataset_path=dataset,
            samples=_samples(),
            run_dir=recorder.run_dir,
            resume=True,
            settings=_settings(),
            clarify=True,
            max_turns=3,
        )


def test_resume_rejects_clarify_protocol_hash_drift(tmp_path):
    """改了协议但没升级版本 / 没另起 run → 续跑必须拒绝。"""
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")
    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "runs",
        settings=_settings(),
        clarify=True,
    )

    run_json = recorder.run_dir / "run.json"
    meta = json.loads(run_json.read_text(encoding="utf-8"))
    meta["clarify"]["protocol_hash"] = "tampered"
    run_json.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(ValueError, match="protocol_hash"):
        RunRecorder.create(
            dataset_path=dataset,
            samples=_samples(),
            run_dir=recorder.run_dir,
            resume=True,
            settings=_settings(),
            clarify=True,
        )


# ---------------------------------------------------------------------------
# 5.0 M3 repair 配置冻结与续跑校验
# ---------------------------------------------------------------------------


def test_run_meta_repair_disabled_by_default_and_old_run_compatible(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")
    recorder = RunRecorder.create(
        dataset_path=dataset, samples=_samples(), root=tmp_path / "runs", settings=_settings()
    )
    run_json = recorder.run_dir / "run.json"
    meta = json.loads(run_json.read_text(encoding="utf-8"))

    assert meta["repair"] == {
        "enabled": False,
        "max_repairs": None,
        "loop_version": None,
        "prompt_hash": None,
    }

    del meta["repair"]
    run_json.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    resumed = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        run_dir=recorder.run_dir,
        resume=True,
        settings=_settings(),
    )
    assert resumed.meta["repair"]["enabled"] is False


def test_run_meta_repair_enabled_locks_frozen_protocol(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")
    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "runs",
        settings=_settings(),
        repair=True,
    )
    meta = json.loads((recorder.run_dir / "run.json").read_text(encoding="utf-8"))

    assert meta["repair"] == {
        "enabled": True,
        "max_repairs": 2,
        "loop_version": REPAIR_LOOP_VERSION,
        "prompt_hash": repair_prompt_hash(),
    }
    assert repair_prompt_hash() == "ef21e183e9cae10ba87822c2c0e2ca1a5ce7c4351654b7bd71067a202d96bdf4"


def test_resume_keeps_matching_repair_run(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")
    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "runs",
        settings=_settings(),
        repair=True,
    )

    resumed = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        run_dir=recorder.run_dir,
        resume=True,
        settings=_settings(),
        repair=True,
    )
    assert resumed.meta["repair"]["enabled"] is True
    assert resumed.meta["repair"]["max_repairs"] == 2


def test_resume_rejects_repair_switch_change(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")
    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "runs",
        settings=_settings(),
    )

    with pytest.raises(ValueError, match="自修复开关"):
        RunRecorder.create(
            dataset_path=dataset,
            samples=_samples(),
            run_dir=recorder.run_dir,
            resume=True,
            settings=_settings(),
            repair=True,
        )


@pytest.mark.parametrize("key", ["max_repairs", "loop_version", "prompt_hash"])
def test_resume_rejects_repair_config_drift(tmp_path, key):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")
    recorder = RunRecorder.create(
        dataset_path=dataset,
        samples=_samples(),
        root=tmp_path / "runs",
        settings=_settings(),
        repair=True,
    )
    max_repairs = 2
    if key == "max_repairs":
        max_repairs = 3
    else:
        run_json = recorder.run_dir / "run.json"
        meta = json.loads(run_json.read_text(encoding="utf-8"))
        meta["repair"][key] = "tampered"
        run_json.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(ValueError, match=key):
        RunRecorder.create(
            dataset_path=dataset,
            samples=_samples(),
            run_dir=recorder.run_dir,
            resume=True,
            settings=_settings(),
            repair=True,
            max_repairs=max_repairs,
        )


def test_repair_rejects_non_positive_max_repairs(tmp_path):
    dataset = tmp_path / "gold.json"
    dataset.write_text("[]", encoding="utf-8")

    with pytest.raises(ValueError, match="max_repairs"):
        RunRecorder.create(
            dataset_path=dataset,
            samples=_samples(),
            root=tmp_path / "runs",
            settings=_settings(),
            repair=True,
            max_repairs=0,
        )
