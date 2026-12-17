"""阶段 7.1 证据页静态快照：导出结构、过滤闸门与基线预配。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.export_evidence import _assert_exportable, export_evidence, pick_baseline
from sqlmate.web.evidence import EvidenceError

DEV_SHA = "a" * 64
DB_SHA = "b" * 64
OLD_RUN = "20261217T090000_m2_dev140_fake-model_aaaa"
NEW_RUN = "20261217T100000_m2m3_dev140_fake-model_aaaa"
TEST_RUN = "20261217T110000_m2_dev140_fake-model_bbbb"


def _run(*, stage: str, split: str = "dev", seed: int = 42) -> dict[str, Any]:
    return {
        "stage": stage,
        "history": "completed",
        "finished_at": "2026-12-17T09:30:00+08:00",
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
        "clarify": {"enabled": True, "max_turns": 2},
        "repair": {"enabled": True, "max_repairs": 2},
    }


def _summary(*, ex: int) -> dict[str, Any]:
    return {
        "total": 140,
        "execution_ok": 140,
        "execution_rate": 1.0,
        "ex": ex,
        "ex_rate": round(ex / 140, 4),
        "ex_final": ex,
        "ex_final_rate": round(ex / 140, 4),
        "by_category": {"clear": {"total": 120}},
        "clarify": {
            "enabled": True,
            "items": 140,
            "detected": 1,
            "divergent": 1,
            "asked": 1,
            "oracle_outcomes": {"matched": 1, "wrong_slot": 0},
            "terminated_reasons": {"clarified": 1},
            "degraded": 0,
            "avg_turns_all": 1.0,
            "avg_turns_asked": 2.0,
        },
        "repair": {
            "enabled": True,
            "items": 140,
            "triggered": 0,
            "recovered": 0,
            "ex_repaired": 0,
            "regressed": 0,
            "stop_reasons": {},
            "insufficient_sample": True,
        },
        "attribution": {"wrong_filter": 1},
    }


def _record(
    sample_id: str,
    *,
    category: str = "clear",
    split: str = "dev",
    ex: bool = True,
    asked_slot: str | None = None,
) -> dict[str, Any]:
    sql = "SELECT COUNT(*) AS n FROM orders"
    attempt = {
        "attempt": 1,
        "sql": sql,
        "execution_ok": True,
        "error_code": None,
        "error_message": None,
        "result_hash": "h1",
        "row_count": 1,
        "truncated": False,
        "ex": ex,
        "latency_s": 0.1,
    }
    return {
        "sample": {
            "id": sample_id,
            "question": f"问题 {sample_id}",
            "category": category,
            "difficulty": "medium",
            "split": split,
            "scope": "global",
            "ambiguity_slot": asked_slot,
            "tables": ["orders"],
            "operators": ["count"],
            "semantics": [{"dimension": "row_grain", "assumption": "每行计 1 单"}],
            # 评测集原始字段：导出物必须把它过滤掉。
            "candidate_sqls": {"a": "SELECT 1"},
        },
        "gold": {"sql": sql, "result_hash": "h1", "row_count": 1, "truncated": False},
        "attempts": [attempt],
        "first_attempt": attempt,
        "final": {
            "sql": sql,
            "ex": ex,
            "attempt_count": 1,
            "error_code": None,
            "failure_type": None,
        },
        "clarify": {
            "final_turn": 2 if asked_slot else 1,
            "detection": {
                "version": "v2",
                "slot": asked_slot,
                "candidates": [],
                "divergent": asked_slot is not None,
                "divergent_pairs": [],
                "reason": "divergent" if asked_slot else "unsupported_slot",
            },
            "oracle_outcome": "matched" if asked_slot else None,
            "asked_slot": asked_slot,
            "terminated_reason": "clarified" if asked_slot else "no_clarify",
            "max_turns": 2,
        },
        "repair": {"triggered": False},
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
    stage: str,
    summary_ex: int,
    records: list[dict[str, Any]],
    split: str = "dev",
) -> Path:
    directory = root / run_id
    directory.mkdir(parents=True)
    (directory / "run.json").write_text(
        json.dumps(_run(stage=stage, split=split), ensure_ascii=False),
        encoding="utf-8",
    )
    (directory / "summary.json").write_text(
        json.dumps(_summary(ex=summary_ex), ensure_ascii=False), encoding="utf-8"
    )
    (directory / "items.jsonl").write_text(
        "\n".join(json.dumps(record, ensure_ascii=False) for record in records) + "\n",
        encoding="utf-8",
    )
    return directory


def test_export_writes_index_and_prepaired_files(tmp_path: Path):
    runs_dir = tmp_path / "runs"
    _write_run(
        runs_dir,
        OLD_RUN,
        stage="m2",
        summary_ex=138,
        records=[
            _record("clear_001"),
            _record("ambiguous_001", category="ambiguous", ex=False),
        ],
    )
    _write_run(
        runs_dir,
        NEW_RUN,
        stage="m2m3",
        summary_ex=139,
        records=[
            _record("clear_001"),
            _record(
                "ambiguous_001",
                category="ambiguous",
                asked_slot="time_range",
            ),
        ],
    )
    out = tmp_path / "evidence"

    result = export_evidence(
        out=out, root=runs_dir, generated_at="2026-12-17T12:00:00+08:00"
    )

    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    assert index["generated_at"] == "2026-12-17T12:00:00+08:00"
    assert index["source"]["run_count"] == 2
    by_id = {run["run_id"]: run for run in index["runs"]}
    assert by_id[NEW_RUN]["baseline_run_id"] == OLD_RUN
    assert by_id[OLD_RUN]["baseline_run_id"] == NEW_RUN
    assert result["generated_at"] == index["generated_at"]

    plain = out / "runs" / f"{NEW_RUN}.json"
    paired = out / "runs" / f"{NEW_RUN}__vs__{OLD_RUN}.json"
    assert plain.is_file() and paired.is_file()

    payload = json.loads(paired.read_text(encoding="utf-8"))
    assert payload["comparison"]["available"] is True
    assert payload["comparison"]["counts"]["fixed"] == 1
    assert payload["run"]["split"] == "dev"
    assert payload["demos"], "至少导出一个 dev 演示样本"

    text = paired.read_text(encoding="utf-8")
    assert "candidate_sqls" not in text


def test_export_ignores_test_runs_and_cleans_stale_files(tmp_path: Path):
    runs_dir = tmp_path / "runs"
    _write_run(
        runs_dir,
        NEW_RUN,
        stage="m2m3",
        summary_ex=139,
        records=[_record("clear_001")],
    )
    _write_run(
        runs_dir,
        TEST_RUN,
        stage="m2",
        summary_ex=60,
        split="test",
        records=[_record("clear_900", split="test")],
    )
    out = tmp_path / "evidence"
    (out / "runs").mkdir(parents=True)
    (out / "runs" / "stale.json").write_text("{}", encoding="utf-8")

    export_evidence(out=out, root=runs_dir)

    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    assert [run["run_id"] for run in index["runs"]] == [NEW_RUN]
    assert not (out / "runs" / "stale.json").exists()
    assert not (out / "runs" / f"{TEST_RUN}.json").exists()


def test_export_single_run_keeps_explicit_baseline(tmp_path: Path):
    runs_dir = tmp_path / "runs"
    _write_run(
        runs_dir,
        OLD_RUN,
        stage="m2",
        summary_ex=138,
        records=[_record("clear_001")],
    )
    _write_run(
        runs_dir,
        NEW_RUN,
        stage="m2m3",
        summary_ex=139,
        records=[_record("clear_001")],
    )
    out = tmp_path / "evidence"

    export_evidence(
        out=out,
        root=runs_dir,
        run_ids=[NEW_RUN],
        baseline_run_id=OLD_RUN,
    )

    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    assert [run["run_id"] for run in index["runs"]] == [NEW_RUN]
    assert index["runs"][0]["baseline_run_id"] == OLD_RUN
    assert (out / "runs" / f"{NEW_RUN}__vs__{OLD_RUN}.json").is_file()


def test_export_rejects_unknown_run_id(tmp_path: Path):
    runs_dir = tmp_path / "runs"
    _write_run(
        runs_dir,
        NEW_RUN,
        stage="m2m3",
        summary_ex=139,
        records=[_record("clear_001")],
    )
    with pytest.raises(EvidenceError):
        export_evidence(out=tmp_path / "evidence", root=runs_dir, run_ids=["nope"])


def test_assert_exportable_blocks_test_split_and_candidate_sqls():
    with pytest.raises(EvidenceError):
        _assert_exportable({"run": {"split": "test"}}, "run")
    with pytest.raises(EvidenceError):
        _assert_exportable({"run": {"split": "dev"}, "nested": [{"candidate_sqls": {}}]}, "run")


def test_pick_baseline_prefers_comparable_m2():
    runs = [
        {"run_id": "new", "stage": "m2m3", "dataset_sha256": "x", "model": "m", "seed": 42, "temperature": 0.0},
        {"run_id": "m2", "stage": "m2", "dataset_sha256": "x", "model": "m", "seed": 42, "temperature": 0.0},
        {"run_id": "other", "stage": "m2", "dataset_sha256": "y", "model": "m", "seed": 42, "temperature": 0.0},
    ]
    assert pick_baseline(runs, "new") == "m2"
