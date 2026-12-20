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
    operators: tuple[str, ...] = (),
    ambiguity_slot: str | None = None,
) -> dict:
    return {
        "sample": {
            "id": sample_id,
            "question": f"问题 {sample_id}",
            "category": category,
            "difficulty": difficulty,
            "scope": scope,
            "tables": list(tables),
            "operators": list(operators),
            "ambiguity_slot": ambiguity_slot,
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
    fast_slice: dict | None = None,
    content_sha256: str | None = None,
) -> None:
    path.mkdir()
    ex = sum(1 for record in records if record["final"]["ex"])
    total = len(records)
    dataset = {
        "sha256": dataset_sha,
        "split": "dev",
        "sample_count": total,
        "fast_slice": fast_slice,
    }
    if content_sha256 is not None:
        dataset["content_sha256"] = content_sha256
    run = {
        "run_id": run_id,
        "stage": stage,
        "dataset": dataset,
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
    assert "### 按 operator" in report
    assert "### 按 ambiguity_slot" in report
    assert "## 分层切片（哪张切片掉了）" in report
    assert "## 成本与延迟" in report
    assert "成对 bootstrap 使用 seed=42" in report
    # 切片表带噪声带 + 判定列；n=5 < 10 → 样本不足，带 = 3/5*100 = 60pp
    assert (
        "| 切片 | 样本数 | 基线 EX | 候选 EX | 变化 | 噪声带 | 判定 |" in report
    )
    assert "| clear | 5 | 40.00% | 60.00% | +20.00pp | 60.00pp | 样本不足 |" in report
    # operator 空 → 回退 untagged；无 ambiguity_slot → 回退 n/a（负向回退分支）
    assert "| untagged | 5 | 40.00% | 60.00% | +20.00pp | 60.00pp | 样本不足 |" in report
    assert "| n/a | 5 | 40.00% | 60.00% | +20.00pp | 60.00pp | 样本不足 |" in report
    # 总体判定块：净增 +1 = +20pp，n=5 → 样本不足
    assert "总体判定" in report
    assert "净增 +1 条" in report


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


def test_build_comparison_writes_dataset_migration_note(tmp_path):
    content = "c" * 64
    base = tmp_path / "base"
    cand = tmp_path / "cand"
    _write_run(
        base, "base", "m0", [_record("s1", True)], semantics_hash=None,
        dataset_sha="old-file",
    )
    _write_run(
        cand, "cand", "m1", [_record("s1", True)], semantics_hash=None,
        dataset_sha="new-file", content_sha256=content,
    )

    report = build_comparison(
        base, cand, resamples=10, legacy_content_sha256=content
    )

    assert "数据集文件重打包" in report
    assert content[:12] in report


def test_validate_comparable_rejects_fast_slice_mismatch():
    base = _run()  # dataset 无 fast_slice
    # 全量 vs fast 切片不能配对
    with pytest.raises(ValueError, match="fast 切片"):
        _validate_comparable(
            base, _run(dataset={"fast_slice": {"size": 40, "seed": 42}})
        )
    # 两个 run 都不带 fast_slice（全量）可以配对
    assert _validate_comparable(base, _run()) is None


def test_validate_comparable_allows_repackage_only_with_declared_content_hash():
    content = "9120db25aac4"
    legacy = _run(dataset={"sha256": "old-file"})  # 历史 run 无 content_sha256
    repacked = _run(dataset={"sha256": "new-file", "content_sha256": content})

    note = _validate_comparable(legacy, repacked, legacy_content_sha256=content)
    assert note and "重打包" in note and content[:12] in note

    # 声明值与实际内容哈希不一致 → 仍拒绝
    with pytest.raises(ValueError, match="数据集"):
        _validate_comparable(legacy, repacked, legacy_content_sha256="deadbeef")

    # 两侧都缺 content_sha256 时不得用同一声明蒙混过关（防误配）
    with pytest.raises(ValueError, match="数据集"):
        _validate_comparable(
            legacy,
            _run(dataset={"sha256": "other-file"}),
            legacy_content_sha256=content,
        )

    # 两侧都有内容哈希且一致 → 放行
    note = _validate_comparable(
        _run(dataset={"sha256": "a", "content_sha256": content}),
        _run(dataset={"sha256": "b", "content_sha256": content}),
    )
    assert note and content[:12] in note


def test_build_comparison_marks_signal_slice(tmp_path, monkeypatch):
    from scripts import compare_runs

    observed = []
    classify = compare_runs.classify_signal

    def capture(delta_pp, n):
        observed.append((delta_pp, n))
        return classify(delta_pp, n)

    monkeypatch.setattr(compare_runs, "classify_signal", capture)
    # n=20 ≥ MIN_SIGNAL_N；基线全错，候选对 12 条 → +60pp，远超 15pp 噪声带 → 信号
    base = tmp_path / "base"
    cand = tmp_path / "cand"
    ids = [f"s{i:02d}" for i in range(20)]
    _write_run(
        base,
        "base",
        "m0",
        [_record(sample_id, False) for sample_id in ids],
        semantics_hash=None,
    )
    _write_run(
        cand,
        "cand",
        "m1",
        [_record(sample_id, index < 12) for index, sample_id in enumerate(ids)],
        semantics_hash="hash",
    )

    report = build_comparison(base, cand, seed=42, resamples=20)

    # 按 category：clear 桶 n=20，带 = 3/20*100 = 15pp，+60pp 判信号
    assert "| clear | 20 | 0.00% | 60.00% | +60.00pp | 15.00pp | 信号 |" in report
    # 总体判定也应是信号
    assert "总体判定：**信号**" in report
    assert observed
    assert all(delta == 60.0 and n == 20 for delta, n in observed)


@pytest.mark.parametrize(("base_new", "candidate_new"), [(False, False), (False, True), (True, False), (True, True)])
def test_first_final_rows_support_old_and_new_runs(base_new, candidate_new):
    from scripts.compare_runs import _overall_table

    old = {"ex": 1, "total": 2, "ex_rate": 0.5}
    new = {**old, "ex_first": 0, "ex_first_rate": 0.0, "ex_final": 1}
    report = "\n".join(_overall_table(new if base_new else old, new if candidate_new else old))
    assert ("| EX@first |" in report) is (base_new or candidate_new)
    assert ("| EX@final |" in report) is (base_new or candidate_new)
    if base_new or candidate_new:
        assert "| EX@first 率 | 0.00% | 0.00% | +0.00pp |" in report
    if candidate_new:
        expected_base = "0" if base_new else "—"
        assert f"| EX@first | {expected_base} / 2 | 0 / 2 | — |" in report


def test_slice_keys_preserve_multiple_operator_memberships():
    from scripts.compare_runs import _slice_keys

    record = _record("a", True, operators=("join", "sum"), ambiguity_slot="sales_amount")
    assert _slice_keys(record, "operator") == ["join", "sum"]
    assert _slice_keys(record, "ambiguity_slot") == ["sales_amount"]
