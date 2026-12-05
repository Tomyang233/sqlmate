from pathlib import Path

import pytest

from sqlmate.evaluation.dataset import DatasetError, load_samples, validate_raw_samples
from sqlmate.evaluation.runner import EvalItem, summarize

SMOKE_PATH = Path(__file__).resolve().parents[2] / "data" / "eval" / "smoke.json"
GOLD_PATH = Path(__file__).resolve().parents[2] / "data" / "eval" / "gold.json"


def _clear_sample(**overrides):
    sample = {
        "id": "clear_001",
        "question": "一共有多少个订单？",
        "gold_sql": "SELECT count(*) AS n FROM orders",
        "category": "clear",
        "difficulty": "simple",
        "tables": ["orders"],
        "operators": ["count"],
    }
    sample.update(overrides)
    return sample


def test_minimal_clear_sample_passes():
    assert validate_raw_samples([_clear_sample()]) == []


def test_smoke_file_still_loads():
    samples = load_samples(SMOKE_PATH)
    assert len(samples) == 10
    assert samples[0].category == "clear"


def test_duplicate_id_rejected():
    issues = validate_raw_samples([_clear_sample(), _clear_sample()])
    assert any("id 重复" in issue for issue in issues)


def test_unknown_table_rejected():
    issues = validate_raw_samples([_clear_sample(tables=["orders", "secret"])])
    assert any("白名单" in issue for issue in issues)


def test_ambiguous_requires_ambiguity():
    sample = _clear_sample(id="ambiguous_001", category="ambiguous")
    issues = validate_raw_samples([sample])
    assert any("必须提供 ambiguity" in issue for issue in issues)


def test_ambiguous_gold_must_be_candidate():
    sample = _clear_sample(
        id="ambiguous_001",
        category="ambiguous",
        ambiguity={
            "slot": "time_range",
            "user_intent": "近 30 天",
            "candidate_sqls": ["SELECT 1", "SELECT 2"],
        },
    )
    issues = validate_raw_samples([sample])
    assert any("candidate_sqls 之一" in issue for issue in issues)


def test_edge_expected_error_must_match_sandbox_codes():
    sample = _clear_sample(id="edge_001", category="edge", expected_error="not_a_code")
    issues = validate_raw_samples([sample])
    assert any("沙箱错误码" in issue for issue in issues)


def test_edge_accepts_new_grouping_code():
    sample = _clear_sample(id="edge_002", category="edge", expected_error="grouping_error")
    assert validate_raw_samples([sample]) == []


def test_clear_rejects_ambiguity():
    sample = _clear_sample(
        ambiguity={"slot": "x", "user_intent": "y", "candidate_sqls": ["SELECT 1", "SELECT 2"]}
    )
    issues = validate_raw_samples([sample])
    assert any("clear 样本不应设置 ambiguity" in issue for issue in issues)


def test_clear_rejects_expected_error():
    sample = _clear_sample(expected_error="syntax_error")
    issues = validate_raw_samples([sample])
    assert any("clear 样本不应设置 expected_error" in issue for issue in issues)


def test_ambiguous_rejects_expected_error():
    sample = _clear_sample(
        id="ambiguous_002",
        category="ambiguous",
        gold_sql="SELECT 1",
        expected_error="syntax_error",
        ambiguity={
            "slot": "time_range",
            "user_intent": "近 30 天",
            "candidate_sqls": ["SELECT 1", "SELECT 2"],
        },
    )
    issues = validate_raw_samples([sample])
    assert any("ambiguous 样本不应设置 expected_error" in issue for issue in issues)


def test_edge_rejects_ambiguity():
    sample = _clear_sample(
        id="edge_003",
        category="edge",
        expected_error="syntax_error",
        ambiguity={
            "slot": "time_range",
            "user_intent": "近 30 天",
            "candidate_sqls": ["SELECT 1", "SELECT 2"],
        },
    )
    issues = validate_raw_samples([sample])
    assert any("edge 样本不应设置 ambiguity" in issue for issue in issues)


def test_load_invalid_file_raises(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('[{"id": "x", "question": "", "gold_sql": ""}]', encoding="utf-8")
    with pytest.raises(DatasetError):
        load_samples(path)


def test_semantics_accepts_known_dimension():
    sample = _clear_sample(
        semantics=[
            {"dimension": "amount_basis", "assumption": "金额使用 payment_value"}
        ]
    )
    assert validate_raw_samples([sample]) == []


def test_semantics_rejects_unknown_dimension():
    sample = _clear_sample(
        semantics=[{"dimension": "not_a_dimension", "assumption": "x"}]
    )
    issues = validate_raw_samples([sample])
    assert any("dimension 必须是" in issue for issue in issues)


def test_semantics_rejects_empty_assumption():
    sample = _clear_sample(semantics=[{"dimension": "time_basis", "assumption": " "}])
    issues = validate_raw_samples([sample])
    assert any("assumption 不能为空" in issue for issue in issues)


def test_semantics_rejects_non_list():
    sample = _clear_sample(semantics={"dimension": "time_basis"})
    issues = validate_raw_samples([sample])
    assert any("semantics 必须是数组" in issue for issue in issues)


def test_gold_samples_all_have_semantics():
    samples = load_samples(GOLD_PATH)

    assert len(samples) == 30
    assert all(sample.semantics for sample in samples)
    assert {
        note.dimension for sample in samples for note in sample.semantics
    } <= {
        "amount_basis",
        "time_basis",
        "customer_grain",
        "order_status",
        "row_grain",
        "null_policy",
    }


def test_summarize_groups_by_dimension():
    results = [
        EvalItem(id="a", question="", gold_sql="", category="clear", difficulty="simple", split="dev", execution_ok=True, ex=True),
        EvalItem(id="b", question="", gold_sql="", category="clear", difficulty="medium", split="dev", execution_ok=True, ex=False),
        EvalItem(id="c", question="", gold_sql="", category="edge", difficulty="hard", split="test", execution_ok=False, ex=False),
    ]
    summary = summarize(results)
    assert summary["by_category"]["clear"] == {
        "total": 2,
        "execution_ok": 2,
        "execution_rate": 1.0,
        "ex": 1,
        "ex_rate": 0.5,
    }
    assert summary["by_category"]["edge"]["total"] == 1
    assert summary["by_split"]["dev"]["ex_rate"] == 0.5
    assert summary["by_difficulty"]["hard"]["execution_rate"] == 0.0
