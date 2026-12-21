import json
import sys
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts import evaluate_rag_pair as pair


@pytest.fixture
def paired_artifacts(tmp_path, monkeypatch):
    monkeypatch.setattr(pair, "N_DEV", 4)
    config = {
        "code": {"schema_hash": "schema", "system_prompt_hash": "prompt"},
        "database": {"manifest_sha256": "db"}, "model": {"name": "model", "max_retries": 6},
        "clarify": {"enabled": True}, "repair": {"enabled": True},
    }
    active = {"id": 7, "snapshot_sha256": pair.sha256_file(pair.SNAPSHOT)}
    dataset = {"split": "dev", "sha256": "data", "sample_count": 4}
    ids = ["a", "b", "c", "d"]
    plan = {
        "knowledge": {"active_build": active}, "shared": config, "dataset": dataset,
        "sample_ids": ids, "semantic_labels": ["wrong_time_basis"],
        "budgets": {"token_growth": 0.20, "p95_wall_growth": 0.25},
    }

    def write(name, data):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    plan_file = write("pair-plan.json", plan)
    for stage in pair.STAGES:
        candidate = stage == "v2-rag"
        meta = {
            **config, "dataset": dataset, "stage": stage, "history": "completed",
            "rag_pair_id": pair.sha256_file(plan_file),
        }
        if candidate:
            meta["knowledge"] = plan["knowledge"]
        write(f"{stage}/run.json", meta)
        rows = []
        for index, sample_id in enumerate(ids):
            valid_ref = "metric.customer-count@1"
            status = ("hit", "hit", "miss", "fallback")[index]
            injected = [valid_ref] if status == "hit" else []
            attempt = {"tokens": {"total_tokens": 100}}
            if candidate:
                attempt["knowledge"] = {
                    "status": status, "build_id": 7, "injected": injected,
                    "citations": injected, "candidates": [{"ref": valid_ref}] if injected else [],
                    "embedding_input_tokens": 4 if status != "fallback" else None,
                    "reason": "index_missing" if status == "fallback" else None,
                }
            success = index < (3 if candidate else 2)
            rows.append({
                "sample": {"id": sample_id, "split": "dev"},
                "final": {"ex": success},
                "gold": {"result_hash": "gold"},
                "attribution": {"label": None if success else "wrong_time_basis"},
                "clarify": {"detection": {"calls": 1, "tokens": {"total_tokens": 10}}},
                "attempts": [attempt],
                "pair_wall_s": 1.1 if candidate else 1.0,
            })
        (tmp_path / stage / "items.jsonl").write_text(
            "\n".join(json.dumps(row) for row in rows), encoding="utf-8"
        )
    return tmp_path


def modify_candidate(directory, update):
    path = directory / "v2-rag/items.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    update(rows)
    path.write_text("\n".join(json.dumps(row) for row in rows))


def test_reports_paired_transitions_and_passes_frozen_gates(paired_artifacts):
    assert pair.report(paired_artifacts)
    report = (paired_artifacts / "rag-pair-report.md").read_text()
    assert "| 总体 | 4 | 50.00% | 75.00% | 1 | 0 | 2 | 1 |" in report
    assert "| hit | 2 | 100.00% | 100.00% | 0 | 0 | 2 | 0 |" in report
    assert "| wrong_time_basis | 2 | 1 |" in report


def test_bad_citation_and_missing_usage_cannot_pass(paired_artifacts):
    def update(rows):
        trace = rows[0]["attempts"][0]["knowledge"]
        trace["option_citations"] = {"payment_value": ["metric.payment-amount@2"]}
        trace["embedding_input_tokens"] = None

    modify_candidate(paired_artifacts, update)
    assert not pair.report(paired_artifacts)
    report = (paired_artifacts / "rag-pair-report.md").read_text()
    assert "澄清选项缺少本轮注入依据" in report
    assert "- [ ] token 增量在预算内" in report


def test_llm_error_makes_run_invalid(paired_artifacts):
    def update(rows):
        rows[0]["attempts"][0]["error_code"] = "llm_error: OpenAIRateLimitError"
        rows[0]["final"]["ex"] = False
        rows[0]["final"]["error_code"] = "llm_error: OpenAIRateLimitError"

    modify_candidate(paired_artifacts, update)
    assert not pair.report(paired_artifacts)
    report = (paired_artifacts / "rag-pair-report.md").read_text()
    assert "运行有效性：无效" in report
    assert "本轮无效，五项验收门均不判定" in report
    assert "## 干净子集诊断" in report
    assert "- [x]" not in report and "- [ ]" not in report
    marker = json.loads((paired_artifacts / "invalid-run.json").read_text())
    assert marker["rag_llm_error_items"] == 1


@pytest.mark.parametrize("field", ["split", "gold", "duplicate"])
def test_non_comparable_records_are_rejected(paired_artifacts, field):
    def update(rows):
        if field == "split":
            rows[0]["sample"]["split"] = "test"
        elif field == "gold":
            rows[0]["gold"]["result_hash"] = "different"
        else:
            rows[1]["sample"]["id"] = rows[0]["sample"]["id"]

    modify_candidate(paired_artifacts, update)
    with pytest.raises(ValueError):
        pair.report(paired_artifacts)


def test_env_file_flag_feeds_settings_before_freeze(tmp_path, monkeypatch):
    base = tmp_path / "base.env"
    base.write_text("LLM_MODEL=base-model\n", encoding="utf-8")
    override = tmp_path / "rag-pair.env"
    override.write_text("LLM_MODEL=override-model\n", encoding="utf-8")
    monkeypatch.delenv("LLM_MODEL", raising=False)
    seen = {}

    def fake_freeze(settings, retrieval):
        assert retrieval.min_similarity == 0.55
        seen["model"] = settings.llm_model
        raise ValueError("预检到此为止")

    monkeypatch.setattr(pair, "freeze", fake_freeze)
    monkeypatch.setattr(
        sys, "argv",
        ["evaluate_rag_pair", str(tmp_path / "out"),
         "--env-file", str(base), "--env-file", str(override)],
    )
    with pytest.raises(SystemExit) as exc:
        pair.main()
    assert exc.value.code == 1
    assert seen["model"] == "override-model"


def test_missing_env_file_is_rejected(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        sys, "argv",
        ["evaluate_rag_pair", str(tmp_path / "out"),
         "--env-file", str(tmp_path / "absent.env")],
    )
    with pytest.raises(SystemExit) as exc:
        pair.main()
    assert exc.value.code == 1
    assert "配置文件不存在" in capsys.readouterr().err


class _Secret:
    def get_secret_value(self) -> str:
        return "secret"


def _freeze_settings(
    monkeypatch: pytest.MonkeyPatch, model_overrides: dict[str, Any] | None = None
) -> Any:
    """把 freeze 的 IO 依赖换成内存对象，只验证配置配对判定。"""
    ref_model: dict[str, Any] = {"name": "model", "base_url": "gw", "max_retries": 3}
    ref_code: dict[str, Any] = {
        "business_semantics_hash": "b", "schema_hash": "s", "system_prompt_hash": "p",
    }
    reference = {
        "run_id": "ref",
        "model": ref_model,
        "clarify": {"enabled": True},
        "repair": {"enabled": True},
        "database": {"manifest_sha256": "db"},
        "code": ref_code,
    }
    common = {
        "dataset": {"sha256": "devsha"},
        "model": {**ref_model, **(model_overrides or {})},
        "clarify": {"enabled": True},
        "repair": {"enabled": True},
        "database": {"manifest_sha256": "db"},
        "code": {**ref_code, "python": "3.10.12"},
    }
    knowledge = {
        "active_build": {
            "id": 1, "snapshot_version": "v", "snapshot_sha256": "snap",
            "embedding_model": "e", "embedding_version": "v",
            "embedding_dim": 4096, "distance_metric": "cosine",
        },
        "embedding_model": "e", "embedding_version": "v",
        "embedding_dim": 4096, "distance_metric": "cosine",
    }
    monkeypatch.setattr(pair, "N_DEV", 2)
    monkeypatch.setattr(pair, "V1_DEV_SHA256", "devsha")
    monkeypatch.setattr(pair, "load_samples", lambda _: [SimpleNamespace(id=f"s{i}", split="dev") for i in range(2)])
    monkeypatch.setattr(pair, "sha256_file", lambda path: "snap" if "olist-" in str(path) else "devsha")
    monkeypatch.setattr(pair, "read_json", lambda path: {"snapshot_version": "v"} if "olist-" in str(path) else reference)
    monkeypatch.setattr(pair, "_build_meta", lambda *a, **k: json.loads(json.dumps(common)))
    monkeypatch.setattr(pair, "KnowledgeLookup", lambda _, retrieval: SimpleNamespace(pin_run=lambda: knowledge))
    return cast(Any, SimpleNamespace(llm_api_key=_Secret(), resolve_embedding_api_key=lambda: _Secret()))


def test_max_retries_is_recorded_as_transport_override(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _freeze_settings(monkeypatch, {"max_retries": 6})
    plan = pair.freeze(settings)
    assert plan["shared"]["model"]["max_retries"] == 6
    assert plan["transport_override"]["differences"] == {"max_retries": {"reference": 3, "current": 6}}


def test_other_model_fields_still_must_match_v1(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _freeze_settings(monkeypatch, {"name": "other"})
    with pytest.raises(ValueError, match=r"model\.name"):
        pair.freeze(settings)


def test_report_states_transport_override(paired_artifacts: Any) -> None:
    plan_path = paired_artifacts / "pair-plan.json"
    plan = json.loads(plan_path.read_text())
    plan["transport_override"] = {
        "differences": {"max_retries": {"reference": 3, "current": 6}},
        "reason": "测试",
    }
    plan_path.write_text(json.dumps(plan))
    for stage in pair.STAGES:
        run_path = paired_artifacts / stage / "run.json"
        meta = json.loads(run_path.read_text())
        meta["rag_pair_id"] = pair.sha256_file(plan_path)
        run_path.write_text(json.dumps(meta))
    pair.report(paired_artifacts)
    report = (paired_artifacts / "rag-pair-report.md").read_text()
    assert "传输层重试策略与 v1 参考的差异：max_retries 3 → 6" in report


def test_report_infers_transport_override_for_legacy_plan(
    paired_artifacts: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """旧计划没写豁免声明时，报告仍要如实标出 3 → 6。"""
    reference = tmp_path / "reference.json"
    reference.write_text(json.dumps({"model": {"max_retries": 3}}), encoding="utf-8")
    monkeypatch.setattr(pair, "REFERENCE", reference)
    pair.report(paired_artifacts)
    report = (paired_artifacts / "rag-pair-report.md").read_text()
    assert "传输层重试策略与 v1 参考的差异：max_retries 3 → 6" in report


def test_legacy_plan_without_transport_override_can_resume(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """旧目录的计划缺 transport_override 时不应被判定为「环境与计划不一致」。"""
    directory = tmp_path / "out"
    directory.mkdir()
    plan = {"dataset": {"sha256": "d"}, "sample_ids": ["a"],
            "knowledge": {"active_build": {"id": 1}, "retrieval": {"min_similarity": 0.50}}, "shared": {}}
    (directory / "pair-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    legacy = {**plan, "transport_override": {"differences": {"max_retries": 3}}}
    def freeze_legacy(settings, retrieval):
        assert retrieval.min_similarity == 0.50
        return legacy

    monkeypatch.setattr(pair, "freeze", freeze_legacy)

    def stop(*args: Any, **kwargs: Any) -> None:
        raise ValueError("续跑到此为止")

    monkeypatch.setattr(pair, "evaluate_file", stop)
    monkeypatch.setattr(sys, "argv", ["evaluate_rag_pair", str(directory)])
    with pytest.raises(SystemExit) as exc:
        pair.main()
    assert exc.value.code == 1
    written = capsys.readouterr().err
    assert "续跑到此为止" in written
    assert "已有配对计划不一致" not in written
