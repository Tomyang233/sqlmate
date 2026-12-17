"""阶段 6.2 能力证据页：只读产物、口径边界与配对比较。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from sqlmate.web import app as app_module
from sqlmate.web import evidence as evidence_module
from sqlmate.web.evidence import (
    EvidenceError,
    RunNotFoundError,
    _bootstrap_ex_diff,
    build_evidence,
    list_runs,
)

DEV_SHA = "a" * 64
DB_SHA = "b" * 64


def _run(
    *,
    stage: str = "m2m3",
    split: str = "dev",
    history: str = "completed",
    seed: int = 42,
    clarify: bool = True,
    repair: bool = True,
) -> dict[str, Any]:
    return {
        "run_id": "ignored",
        "stage": stage,
        "history": history,
        "finished_at": "2026-12-13T21:32:49+08:00",
        "dataset": {
            "path": "data/eval/gold.json",
            "sha256": DEV_SHA,
            "sample_count": 140,
            "split": split,
            "fast_slice": None,
        },
        "model": {
            "name": "Fake-Model",
            "temperature": 0.0,
            "seed": seed,
            "enable_thinking": False,
        },
        "database": {"manifest_sha256": DB_SHA, "max_rows": 1000},
        "code": {
            "system_prompt_hash": "sys",
            "schema_hash": "schema",
            "business_semantics_hash": "biz",
            "business_semantics_version": "v2",
        },
        "clarify": {"enabled": clarify, "max_turns": 2},
        "repair": {"enabled": repair, "max_repairs": 2},
    }


def _summary(
    *,
    ex: int,
    total: int = 140,
    clear_total: int = 10,
    clarify: bool = False,
    repair: bool = False,
) -> dict[str, Any]:
    return {
        "total": total,
        "execution_ok": total,
        "execution_rate": 1.0,
        "ex": ex,
        "ex_rate": round(ex / total, 4),
        "ex_final": ex,
        "ex_final_rate": round(ex / total, 4),
        "ex_first": ex,
        "by_category": {"clear": {"total": clear_total}},
        "clarify": {
            "enabled": clarify,
            "divergent": 4,
            "asked": 2,
            "oracle_outcomes": {"matched": 2, "wrong_slot": 0},
        },
        "repair": {
            "enabled": repair,
            "triggered": 1,
            "recovered": 1,
            "ex_repaired": 1,
            "regressed": 0,
            "insufficient_sample": True,
        },
        "attribution": {"wrong_filter": 2, "ambiguous_intent": 1},
    }


def _record(
    sample_id: str,
    *,
    category: str = "clear",
    split: str = "dev",
    ex: bool = True,
    divergent: bool = False,
    asked_slot: str | None = None,
    repair_triggered: bool = False,
    llm_error: bool = False,
    gold_slot: str | None = None,
) -> dict[str, Any]:
    sql = "SELECT order_id FROM orders"
    error_code = "llm_error_timeout" if llm_error else None
    first = {
        "attempt": 1,
        "sql": sql,
        "execution_ok": not llm_error,
        "error_code": error_code,
        "error_message": "boom" if llm_error else None,
        "result_hash": "h1",
        "row_count": 1,
        "truncated": False,
        "ex": ex,
        "latency_s": 0.2,
    }
    attempts = [first]
    if repair_triggered:
        first["execution_ok"] = False
        first["error_code"] = "table_not_found"
        first["error_message"] = 'relation "c" does not exist'
        attempts.append(
            {
                "attempt": 2,
                "sql": "SELECT o.order_id FROM orders o",
                "execution_ok": True,
                "error_code": None,
                "error_message": None,
                "result_hash": "h2",
                "row_count": 2,
                "truncated": False,
                "ex": True,
                "latency_s": 0.3,
            }
        )
    clarify = {
        "final_turn": 2 if asked_slot else 1,
        "detection": {
            "version": "v2",
            "slot": asked_slot if divergent else None,
            "candidates": [
                {"option_id": asked_slot, "sql": sql, "execution_ok": True, "error_code": None, "row_count": 1}
            ]
            if divergent
            else [],
            "divergent": divergent,
            "divergent_pairs": [{"left": "a", "right": "b", "reason": "结果集内容不一致"}]
            if divergent
            else [],
            "reason": "divergent" if divergent else "unsupported_slot",
        },
        "oracle_outcome": "matched" if asked_slot else None,
        "asked_slot": asked_slot,
        "terminated_reason": "clarified" if asked_slot else "no_clarify",
        "max_turns": 2,
    }
    return {
        "sample": {
            "id": sample_id,
            "question": f"问题 {sample_id}",
            "category": category,
            "difficulty": "medium",
            "split": split,
            "scope": "global",
            "ambiguity_slot": gold_slot,
            "tables": ["orders"],
            "operators": ["count"],
            "semantics": [
                {"dimension": "row_grain", "assumption": "每行计 1 单"},
                {"dimension": "time_basis", "assumption": "使用下单时间"},
                {"dimension": "null_policy", "assumption": "排除 NULL"},
                {"dimension": "extra", "assumption": "不应展示"},
            ],
        },
        "gold": {
            "sql": "SELECT order_id FROM orders",
            "result_hash": "h2" if repair_triggered else "h1",
            "row_count": 1,
            "truncated": False,
        },
        "attempts": attempts,
        "first_attempt": first,
        "final": {
            "sql": attempts[-1]["sql"],
            "ex": ex,
            "attempt_count": len(attempts),
            "error_code": error_code,
            "failure_type": None,
        },
        "clarify": clarify,
        "repair": {
            "triggered": repair_triggered,
            "repair_count": 1 if repair_triggered else 0,
            "stop_reason": "recovered" if repair_triggered else None,
            "initial_error_code": "table_not_found" if repair_triggered else None,
            "recovered": repair_triggered,
            "ex_repaired": repair_triggered,
        },
        "attribution": {
            "label": "wrong_filter",
            "failure_type": "semantic",
            "source": "rule",
            "detail": "筛选条件不同",
        },
    }


def _write_run(
    root: Path,
    run_id: str,
    *,
    run: dict[str, Any] | None = None,
    summary: dict[str, Any] | None = None,
    records: list[dict[str, Any]] | None = None,
) -> Path:
    directory = root / run_id
    directory.mkdir(parents=True)
    payload = run or _run()
    payload["run_id"] = run_id
    (directory / "run.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    (directory / "summary.json").write_text(
        json.dumps(summary or _summary(ex=1), ensure_ascii=False), encoding="utf-8"
    )
    lines = [json.dumps(record, ensure_ascii=False) for record in (records or [])]
    (directory / "items.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return directory


def test_list_runs_keeps_completed_dev_only(tmp_path: Path):
    _write_run(tmp_path, "20260101_a", run=_run(stage="m2"), records=[_record("clear_001")])
    _write_run(tmp_path, "20260102_b", run=_run(split="test"), records=[_record("clear_002")])
    _write_run(
        tmp_path,
        "20260103_c",
        run=_run(history="running"),
        records=[_record("clear_003")],
    )
    (tmp_path / "20260104_d").mkdir()
    dev40 = _run()
    dev40["dataset"]["sample_count"] = 40
    _write_run(tmp_path, "20260105_e", run=dev40, records=[_record("clear_005")])

    runs = list_runs(tmp_path)
    assert [run["run_id"] for run in runs] == ["20260101_a"]
    assert runs[0]["split"] == "dev"
    assert runs[0]["sample_count"] == 140


def test_build_evidence_has_boundary_cards_and_dev_demos(tmp_path: Path):
    records = [
        _record("clear_001"),
        _record("clear_002"),
        _record(
            "ambiguous_001",
            category="ambiguous",
            divergent=True,
            asked_slot="time_range",
            gold_slot="time_range",
        ),
        _record("clear_003", repair_triggered=True),
        _record("test_001", split="test"),
    ]
    _write_run(
        tmp_path,
        "20260101_a",
        run=_run(stage="m2m3"),
        summary=_summary(ex=3, clear_total=3, clarify=True, repair=True),
        records=records,
    )

    data = build_evidence("20260101_a", root=tmp_path)
    assert data["boundary"]["statements"]
    assert data["boundary"]["summary"]
    meta = {item["label"]: item["value"] for item in data["boundary"]["meta"]}
    assert meta["run_id"] == "20260101_a"
    assert meta["模型"] == "Fake-Model"
    assert meta["seed"] == 42
    assert meta["温度"] == 0.0
    assert meta["数据集 sha256"] == DEV_SHA

    assert {card["key"] for card in data["cards"]} == {
        "ex",
        "execution",
        "false_clarify",
        "clarify",
        "repair",
    }
    for card in data["cards"]:
        assert card["run_id"] == "20260101_a"
        assert isinstance(card["denominator"], int)

    # 4 条 dev 记录，test 样本不进入演示。
    assert len(data["demos"]) == 3
    assert all(demo["id"] != "test_001" for demo in data["demos"])
    kinds = [demo["kind"] for demo in data["demos"]]
    assert kinds == ["clear", "ambiguous", "repair"]

    ambiguous = data["demos"][1]
    assert ambiguous["confirm"]["question"]["slot"] == "time_range"
    assert ambiguous["confirm"]["question"]["options"][0]["default"] is True
    assert ambiguous["confirm"]["oracle_outcome"] == "matched"
    assert len(ambiguous["understood"]["semantics"]) <= 3

    repair = data["demos"][2]
    detail = repair["groups"]["execution_repair"]["repair"]
    assert detail["initial_error_code"] == "table_not_found"
    assert detail["reverted"] is False
    assert repair["groups"]["sql_origin"]["trace"]["parse_ok"] is True
    assert repair["groups"]["verdict"]["hash_match"] is True


def test_false_clarify_counts_divergent_or_asked_with_upper_bound(tmp_path: Path):
    records = [
        _record("clear_001", divergent=True),
        _record("clear_002", asked_slot="time_range"),
        _record("clear_003"),
    ]
    _write_run(
        tmp_path,
        "20260101_a",
        summary=_summary(ex=0, clear_total=10),
        records=records,
    )

    data = build_evidence("20260101_a", root=tmp_path)
    false_clarify = data["false_clarify"]
    assert false_clarify["count"] == 2
    assert false_clarify["clear_total"] == 10
    assert false_clarify["rate"] == 0.2
    assert false_clarify["upper_bound"] == 0.3
    card = next(card for card in data["cards"] if card["key"] == "false_clarify")
    assert card["denominator"] == 10
    assert "仅 v1 六槽位" in card["note"]


def test_zero_false_clarify_reports_rule_of_three_upper_bound(tmp_path: Path):
    _write_run(
        tmp_path,
        "20260101_a",
        summary=_summary(ex=1, clear_total=10),
        records=[_record("clear_001")],
    )
    data = build_evidence("20260101_a", root=tmp_path)
    card = next(card for card in data["cards"] if card["key"] == "false_clarify")
    assert "0/N 上界" in card["note"]
    assert "30.00%" in card["note"]


def test_run_id_rejects_traversal_and_missing(tmp_path: Path):
    _write_run(tmp_path, "20260101_a", records=[_record("clear_001")])
    with pytest.raises(EvidenceError):
        build_evidence("../20260101_a", root=tmp_path)
    with pytest.raises(EvidenceError):
        build_evidence("20260101_a/../../etc", root=tmp_path)
    with pytest.raises(RunNotFoundError):
        build_evidence("20260102_missing", root=tmp_path)


def test_build_evidence_rejects_same_baseline(tmp_path: Path):
    _write_run(tmp_path, "20260101_a", records=[_record("clear_001")])
    with pytest.raises(EvidenceError):
        build_evidence("20260101_a", "20260101_a", root=tmp_path)


def _comparison_runs(tmp_path: Path, *, candidate_seed: int = 42) -> None:
    baseline_records = []
    candidate_records = []
    for index in range(12):
        sample_id = f"clear_{index:03d}"
        base_ex = index >= 3
        cand_ex = index >= 3
        if index == 1:
            base_ex, cand_ex = False, True
        if index == 2:
            base_ex, cand_ex = True, False
        if index == 9:
            base_ex, cand_ex = False, False
        baseline_records.append(_record(sample_id, ex=base_ex))
        candidate_records.append(
            _record(sample_id, ex=cand_ex, llm_error=(index == 4))
        )
    _write_run(
        tmp_path,
        "20260101_m2",
        run=_run(stage="m2", seed=42),
        summary=_summary(ex=7, total=12, clear_total=12),
        records=baseline_records,
    )
    _write_run(
        tmp_path,
        "20260102_m2m3",
        run=_run(stage="m2m3", seed=candidate_seed),
        summary=_summary(ex=7, total=12, clear_total=12),
        records=candidate_records,
    )


def test_paired_comparison_reports_flips_and_excludes_llm_errors(tmp_path: Path):
    _comparison_runs(tmp_path)
    data = build_evidence("20260102_m2m3", "20260101_m2", root=tmp_path)
    comparison = data["comparison"]
    assert comparison["available"] is True
    assert comparison["usable"] == 11
    assert comparison["llm_error_ids"] == ["clear_004"]
    assert comparison["insufficient_sample"] is False
    assert comparison["counts"]["fixed"] == 1
    assert comparison["counts"]["regressed"] == 1
    assert comparison["counts"]["net"] == 0
    assert comparison["ci"]["resamples"] == 1000
    assert comparison["ci"]["seed"] == 42
    assert comparison["fixed"][0]["id"] == "clear_001"
    assert comparison["regressed"][0]["id"] == "clear_002"


def test_paired_comparison_marks_insufficient_sample(tmp_path: Path):
    baseline_records = [_record(f"clear_{index:03d}", ex=index % 2 == 0) for index in range(4)]
    candidate_records = [_record(f"clear_{index:03d}", ex=True) for index in range(4)]
    _write_run(
        tmp_path,
        "20260101_m2",
        run=_run(stage="m2"),
        summary=_summary(ex=2, total=4, clear_total=4),
        records=baseline_records,
    )
    _write_run(
        tmp_path,
        "20260102_m2m3",
        run=_run(stage="m2m3"),
        summary=_summary(ex=4, total=4, clear_total=4),
        records=candidate_records,
    )
    comparison = build_evidence(
        "20260102_m2m3", "20260101_m2", root=tmp_path
    )["comparison"]
    assert comparison["available"] is True
    assert comparison["insufficient_sample"] is True
    assert comparison["rates"] is None
    assert comparison["ci"] is None


def test_paired_comparison_rejects_config_mismatch(tmp_path: Path):
    _comparison_runs(tmp_path, candidate_seed=7)
    comparison = build_evidence(
        "20260102_m2m3", "20260101_m2", root=tmp_path
    )["comparison"]
    assert comparison["available"] is False
    assert any("seed" in issue for issue in comparison["issues"])
    assert comparison["counts"] == {}


def test_bootstrap_is_deterministic():
    ids = ["a", "b", "c", "d"]
    base = {"a": False, "b": False, "c": True, "d": True}
    cand = {"a": True, "b": False, "c": True, "d": False}
    assert _bootstrap_ex_diff(ids, base, cand, seed=42) == _bootstrap_ex_diff(
        ids, base, cand, seed=42
    )


def _client(monkeypatch, root: Path) -> TestClient:
    monkeypatch.setattr(
        evidence_module,
        "get_settings",
        lambda: SimpleNamespace(artifacts_dir=root),
    )
    monkeypatch.setattr(app_module, "list_runs", evidence_module.list_runs)
    monkeypatch.setattr(app_module, "build_evidence", evidence_module.build_evidence)
    return TestClient(app_module.app)


def test_evidence_api_lists_runs_and_returns_payload(tmp_path: Path, monkeypatch):
    _write_run(tmp_path, "20260101_a", records=[_record("clear_001")])
    client = _client(monkeypatch, tmp_path)

    runs = client.get("/api/evidence/runs")
    assert runs.status_code == 200
    assert [run["run_id"] for run in runs.json()["runs"]] == ["20260101_a"]

    response = client.get("/api/evidence", params={"run_id": "20260101_a"})
    assert response.status_code == 200
    body = response.json()
    assert body["run"]["run_id"] == "20260101_a"
    assert body["boundary"]["statements"]
    assert body["demos"][0]["id"] == "clear_001"


def test_evidence_api_returns_404_and_400(tmp_path: Path, monkeypatch):
    _write_run(tmp_path, "20260101_a", records=[_record("clear_001")])
    client = _client(monkeypatch, tmp_path)

    missing = client.get("/api/evidence", params={"run_id": "20260102_missing"})
    assert missing.status_code == 404

    traversal = client.get("/api/evidence", params={"run_id": "../20260101_a"})
    assert traversal.status_code == 400


def test_evidence_api_excludes_test_samples_from_public_response(tmp_path: Path, monkeypatch):
    """公网入口不得展示 test 封存样本：即使产物里混入 test 记录也被过滤。"""
    _write_run(
        tmp_path, "20260101_a",
        records=[_record("clear_001", split="dev"), _record("edge_001", split="test")],
    )
    client = _client(monkeypatch, tmp_path)
    response = client.get("/api/evidence", params={"run_id": "20260101_a"})
    assert response.status_code == 200
    demo_ids = [demo["id"] for demo in response.json()["demos"]]
    assert "clear_001" in demo_ids
    assert "edge_001" not in response.text
