"""数据集审计的统计边界；不加载模型或数据库。"""

import json
import sys

import pytest

from scripts.analyze_eval_distribution import analyze, contingency, main, markdown


def test_independent_and_perfect_association():
    assert contingency(["a", "a", "b", "b"], ["x", "y", "x", "y"])["cramers_v"] == 0
    assert contingency(["a", "a", "b", "b"], ["x", "x", "y", "y"])["cramers_v"] == pytest.approx(1)


def test_contingency_numeric_details_and_sparsity():
    result = contingency(
        ["a"] * 10 + ["b"] * 10,
        ["x"] * 8 + ["y"] * 2 + ["x"] * 2 + ["y"] * 8,
    )

    assert result["counts"] == [[8, 2], [2, 8]]
    assert result["row_percentages"] == [[80, 20], [20, 80]]
    assert result["cramers_v"] == pytest.approx(0.6)
    assert result["expected_below_5_fraction"] == 0.0


def test_empty_and_constant_are_undefined():
    assert contingency([], [])["cramers_v"] is None
    assert contingency(["a", "a"], ["x", "y"])["cramers_v"] is None
    assert analyze([])["total"] == 0


def test_defaults_duplicates_and_feature_presence():
    samples = [
        {"id": "a", "category": "clear", "difficulty": "simple", "split": "dev",
         "tables": ["sellers", "sellers"], "operators": []},
        {"id": "a", "category": "edge", "difficulty": "hard", "split": "test",
         "scope": "global", "tables": [], "operators": []},
    ]
    report = analyze(samples)
    assert report["duplicate_ids"] == {"a": 2}
    assert report["distributions"]["scope"] == {"global": 2}
    feature = next(x for x in report["feature_associations"] if x["target"] == "category")
    assert feature["support"] == 1
    assert feature["counts"] == [[0, 1], [1, 0]]
    assert feature["row_percentages"] == [[0, 100], [100, 0]]
    assert {"feature": "tables:sellers", "target": "category", "support": 1,
            "absent_groups": ["edge"]} in report["coverage_gaps"]
    assert "scope" not in samples[0]


def test_missing_metadata_and_malformed_array():
    report = analyze([{}])
    assert report["missing_fields"]["id"] == 1
    assert report["missing_fields"]["tables"] == 1
    assert report["unique_ids"] == 0
    with pytest.raises(ValueError, match="tables"):
        analyze([{"tables": "orders"}])
    with pytest.raises(ValueError, match="tables"):
        analyze([{"tables": ["orders", ""]}])
    with pytest.raises(ValueError, match="数组"):
        analyze({})


def test_analyze_rejects_non_object_and_invalid_feature_values():
    with pytest.raises(ValueError, match="不是对象"):
        analyze([1])
    with pytest.raises(ValueError, match="operators"):
        analyze([{"operators": ["filter", 1]}])
    report = analyze([{"id": 1, "category": "clear", "tables": [], "operators": []}])
    assert report["missing_fields"]["id"] == 1
    assert report["duplicate_ids"] == {}
    assert len(report["cross_tabs"]) == 6


def test_markdown_renders_sections_tables_and_escapes():
    report = analyze([
        {
            "id": "a",
            "category": "clear",
            "difficulty": "simple",
            "split": "dev",
            "tables": ["a|b\nc"],
            "operators": [],
        }
    ])
    report.update({
        "generated_at": "2026-01-01T00:00:00+00:00",
        "input": "gold.json",
        "sha256": "abc",
    })

    rendered = markdown(report)

    assert "# 数据集分布审计" in rendered
    assert "## 字段缺失" in rendered
    assert "## 基础分布" in rendered
    assert "## category × difficulty" in rendered
    assert "## 表、算子关联（按 V 降序）" in rendered
    assert "## 覆盖空缺" in rendered
    assert "a\\|b c" in rendered


def test_main_prints_and_writes_reports(tmp_path, monkeypatch, capsys):
    source = tmp_path / "gold.json"
    source.write_text(
        json.dumps([{
            "id": "a",
            "category": "clear",
            "difficulty": "simple",
            "split": "dev",
            "tables": ["orders"],
            "operators": [],
        }]),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        sys, "argv", ["analyze_eval_distribution.py", "--input", str(source)]
    )

    main()

    assert "# 数据集分布审计" in capsys.readouterr().out

    output = tmp_path / "out"
    monkeypatch.setattr(
        sys,
        "argv",
        ["analyze_eval_distribution.py", "--input", str(source), "--output", str(output)],
    )

    main()

    run_dir = next(output.iterdir())
    assert (run_dir / "report.json").exists()
    assert (run_dir / "report.md").exists()
    assert str(run_dir.resolve()) in capsys.readouterr().out


def test_main_rejects_missing_input(tmp_path, monkeypatch):
    monkeypatch.setattr(
        sys,
        "argv",
        ["analyze_eval_distribution.py", "--input", str(tmp_path / "missing.json")],
    )

    with pytest.raises(SystemExit) as excinfo:
        main()

    assert excinfo.value.code == 2
