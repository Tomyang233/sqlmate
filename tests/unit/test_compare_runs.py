import inspect
import json
import sys

import pytest

from scripts.compare_runs import (
    _change_list,
    _clip,
    _ex,
    _label,
    _pp,
    _read_records,
    _validate_comparable,
    bootstrap_ex_diff,
    build_comparison,
    main,
    paired_counts,
)


def test_paired_counts_classifies_all_transitions():
    ids = ["a", "b", "c", "d"]
    base_ex = {"a": True, "b": True, "c": False, "d": False}
    cand_ex = {"a": True, "b": False, "c": True, "d": False}

    counts = paired_counts(ids, base_ex, cand_ex)

    assert counts == {
        "total": 4,
        "both_pass": 1,
        "both_fail": 1,
        "fixed": 1,
        "regressed": 1,
        "net": 0,
    }


def test_bootstrap_ci_is_deterministic_and_brackets_estimate():
    ids = [f"s{index:02d}" for index in range(20)]
    base_ex = {sample_id: False for sample_id in ids}
    cand_ex = {sample_id: index < 10 for index, sample_id in enumerate(ids)}

    first = bootstrap_ex_diff(ids, base_ex, cand_ex, seed=42, resamples=200)
    second = bootstrap_ex_diff(ids, base_ex, cand_ex, seed=42, resamples=200)

    assert first == second
    assert first[0] <= 0.5 <= first[1]


def test_bootstrap_ci_handles_empty_input():
    assert bootstrap_ex_diff([], {}, {}, resamples=10) == (0.0, 0.0)
    assert bootstrap_ex_diff(["a"], {"a": True}, {"a": True}, resamples=0) == (0.0, 0.0)


def test_bootstrap_ci_uses_paired_difference_and_defaults():
    signature = inspect.signature(bootstrap_ex_diff)
    assert signature.parameters["seed"].default == 42
    assert signature.parameters["resamples"].default == 2000

    ids = ["a", "b"]
    base = {"a": True, "b": True}
    cand = {"a": False, "b": False}

    assert bootstrap_ex_diff(ids, base, cand, seed=1, resamples=1) == (-1.0, -1.0)


def test_formatting_helpers_cover_boundaries():
    assert _pp(0.0) == "+0.00pp"
    assert _pp(-0.0123) == "-1.23pp"

    assert _ex({"final": {"ex": True}})
    assert not _ex({"final": {}})
    assert not _ex({})

    assert _label({"attribution": {"label": "wrong_filter"}, "final": {}}) == "wrong_filter"
    assert _label({"attribution": {}, "final": {"error_code": "boom"}}) == "boom"
    assert _label({}) == "未归因"

    assert _clip("x" * 140) == "x" * 140
    assert _clip("x" * 141) == "x" * 139 + "…"


def test_read_records_skips_blank_and_stops_at_malformed_line(tmp_path):
    path = tmp_path / "items.jsonl"
    path.write_text(
        '{"sample": {"id": "a"}, "final": {"ex": true}}\n'
        "\n"
        '{"sample": {}}\n'
        "not-json\n"
        '{"sample": {"id": "b"}, "final": {"ex": true}}\n',
        encoding="utf-8",
    )

    records = _read_records(path)

    assert set(records) == {"a"}


def _run(**overrides):
    run = {
        "dataset": {"sha256": "data"},
        "code": {
            "system_prompt_hash": "prompt",
            "schema_hash": "schema",
        },
        "database": {"manifest_sha256": "manifest"},
        "model": {
            "name": "model",
            "temperature": 0.0,
            "seed": 42,
            "enable_thinking": False,
        },
    }
    for key, value in overrides.items():
        run[key] = {**run[key], **value}
    return run


def test_validate_comparable_rejects_dataset_or_model_drift():
    base = _run()
    assert _validate_comparable(base, _run()) is None

    with pytest.raises(ValueError, match="数据集"):
        _validate_comparable(base, _run(dataset={"sha256": "other"}))
    with pytest.raises(ValueError, match="模型配置"):
        _validate_comparable(base, _run(model={"temperature": 0.7}))
    with pytest.raises(ValueError, match="system_prompt_hash"):
        _validate_comparable(base, _run(code={"system_prompt_hash": "other"}))
    with pytest.raises(ValueError, match="schema_hash"):
        _validate_comparable(base, _run(code={"schema_hash": "other"}))
    with pytest.raises(ValueError, match="manifest"):
        _validate_comparable(base, _run(database={"manifest_sha256": "other"}))


def _record(
    sample_id: str,
    ex: bool,
    label: str | None = None,
    *,
    category: str = "clear",
    difficulty: str = "simple",
    scope: str = "global",
    tables: tuple[str, ...] = ("orders",),
) -> dict:
    return {
        "sample": {
            "id": sample_id,
            "question": f"问题 {sample_id}",
            "category": category,
            "difficulty": difficulty,
            "scope": scope,
            "tables": list(tables),
        },
        "final": {"ex": ex, "error_code": label},
        "attribution": {"label": label, "detail": ""} if label else {},
    }


def _write_run(
    path,
    run_id: str,
    stage: str,
    records: list[dict],
    *,
    semantics_hash: str | None,
    dataset_sha: str = "data",
) -> None:
    path.mkdir()
    ex = sum(1 for record in records if record["final"]["ex"])
    total = len(records)
    run = {
        "run_id": run_id,
        "stage": stage,
        "dataset": {"sha256": dataset_sha, "split": "dev", "sample_count": total},
        "code": {
            "system_prompt_hash": "prompt",
            "schema_hash": "schema",
            "business_semantics_hash": semantics_hash,
        },
        "database": {"manifest_sha256": "manifest"},
        "model": {
            "name": "model",
            "temperature": 0.0,
            "seed": 42,
            "enable_thinking": False,
        },
    }
    summary = {
        "total": total,
        "ex": ex,
        "ex_rate": ex / total,
        "execution_rate": 1.0,
        "gold_errors": 0,
        "llm_errors": 0,
        "tokens": {"input_tokens": 10, "output_tokens": 2},
        "avg_latency_s": 1.0,
        "p50_latency_s": 0.5,
        "p95_latency_s": 2.0,
    }
    (path / "run.json").write_text(json.dumps(run), encoding="utf-8")
    (path / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (path / "items.jsonl").write_text(
        "\n".join(json.dumps(record) for record in records) + "\n",
        encoding="utf-8",
    )


def test_build_comparison_covers_paired_and_slice_tables(tmp_path):
    base = tmp_path / "base"
    cand = tmp_path / "cand"
    _write_run(
        base,
        "base",
        "m0",
        [
            _record("s1", True),
            _record("s2", False, "wrong_filter"),
            _record("s3", False, "wrong_filter"),
            _record("s4", True),
            _record("s5", False),
        ],
        semantics_hash=None,
    )
    _write_run(
        cand,
        "cand",
        "m1",
        [
            _record("s1", True),
            _record("s2", True),
            _record("s3", True),
            _record("s4", False, "column_not_found"),
            _record("s5", False),
        ],
        semantics_hash="hash",
    )

    report = build_comparison(base, cand, seed=42, resamples=20)

    assert "| EX | 2 / 5 | 3 / 5 | +1 |" in report
    assert "| EX 率 | 40.00% | 60.00% | +20.00pp |" in report
    assert "| 失败 → 正确 | 2 |" in report
    assert "| 正确 → 失败 | 1 |" in report
    assert "| wrong_filter | 2 | 0 | -2 |" in report
    assert "| column_not_found | 0 | 1 | +1 |" in report
    assert "| business_semantics_hash | `None` | `hash` |" in report
    assert "| s2 | clear | simple | global | wrong_filter |" in report
    assert "| s3 | clear | simple | global | wrong_filter |" in report
    assert "| s4 | clear | simple | global | column_not_found |" in report
    assert "| s1 | clear | simple | global |" not in report
    assert "| clear | 5 | 40.00% | 60.00% | +20.00pp |" in report
    assert "| 1 | 5 | 40.00% | 60.00% | +20.00pp |" in report
    assert "| 输入 tokens | 10 | 10 |" in report
    assert "### 按 category" in report
    assert "### 按 table_count" in report
    assert "## 成本与延迟" in report
    assert "成对 bootstrap 使用 seed=42" in report


def test_change_list_handles_empty_records():
    assert _change_list("失败 → 正确", [], "基线归因") == [
        "## 失败 → 正确",
        "",
        "无。",
        "",
    ]


def test_build_comparison_defaults_and_rejects_dataset_drift(tmp_path):
    signature = inspect.signature(build_comparison)
    assert signature.parameters["seed"].default == 42
    assert signature.parameters["resamples"].default == 2000

    base = tmp_path / "base"
    cand = tmp_path / "cand"
    _write_run(base, "base", "m0", [_record("s1", True)], semantics_hash=None)
    _write_run(
        cand,
        "cand",
        "m1",
        [_record("s1", True)],
        semantics_hash="hash",
        dataset_sha="other",
    )

    with pytest.raises(ValueError, match="数据集"):
        build_comparison(base, cand)


def test_build_comparison_rejects_different_sample_sets(tmp_path):
    base = tmp_path / "base"
    cand = tmp_path / "cand"
    _write_run(base, "base", "m0", [_record("s1", True)], semantics_hash=None)
    _write_run(cand, "cand", "m1", [_record("s2", True)], semantics_hash="hash")

    with pytest.raises(ValueError, match="样本 ID"):
        build_comparison(base, cand)


def test_main_writes_report_to_candidate_dir(tmp_path, monkeypatch):
    base = tmp_path / "base"
    cand = tmp_path / "cand"
    _write_run(base, "base", "m0", [_record("s1", True)], semantics_hash=None)
    _write_run(cand, "cand", "m1", [_record("s1", True)], semantics_hash="hash")
    monkeypatch.setattr(
        sys, "argv", ["compare_runs.py", str(base), str(cand)]
    )

    main()

    output = cand / f"comparison_vs_{base.name}.md"
    assert output.exists()
    assert "seed=42、2000 次" in output.read_text(encoding="utf-8")
