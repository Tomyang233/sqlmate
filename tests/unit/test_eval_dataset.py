from pathlib import Path

import pytest

from sqlmate.evaluation.dataset.dataset import (
    DatasetError,
    content_sha256,
    load_samples,
    parse_sample,
    validate_raw_samples,
)
from sqlmate.evaluation.results import EvalItem
from sqlmate.evaluation.summary import summarize

SMOKE_PATH = Path(__file__).resolve().parents[2] / "data" / "eval" / "smoke.json"
GOLD_PATH = Path(__file__).resolve().parents[2] / "data" / "eval" / "dev.json"


def test_public_dataset_excludes_sealed_test_samples():
    """公开仓库只保留 dev；test 已移到仓库外，不能靠字段过滤兜底。"""
    import json

    raw = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    assert raw and all(item.get("split") == "dev" for item in raw)


def test_content_sha256_ignores_order_and_formatting(tmp_path):
    import json

    items = [
        {"id": "b", "split": "dev", "question": "q2", "gold_sql": "select 2"},
        {"id": "a", "split": "dev", "question": "q1", "gold_sql": "select 1"},
    ]
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    first.write_text(json.dumps(items), encoding="utf-8")
    second.write_text(json.dumps(list(reversed(items)), indent=4), encoding="utf-8")

    assert content_sha256(first) == content_sha256(second)

    changed = tmp_path / "changed.json"
    changed.write_text(json.dumps([{**items[0], "question": "q3"}, items[1]]), encoding="utf-8")
    assert content_sha256(changed) != content_sha256(first)

CUSTOMER_UNIQUE_ID = "861eff4718e2c1e5e0f9a4f0b9a1c1e5"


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


def _customer_sample(**overrides):
    sample = {
        "id": "clear_101",
        "question": "我最近一单用的什么支付方式？",
        "gold_sql": (
            "SELECT p.payment_type FROM order_payments p "
            "JOIN orders o ON o.order_id = p.order_id "
            "JOIN customers c ON c.customer_id = o.customer_id "
            f"WHERE c.customer_unique_id = '{CUSTOMER_UNIQUE_ID}' "
            "ORDER BY o.order_purchase_timestamp DESC LIMIT 1"
        ),
        "category": "clear",
        "difficulty": "simple",
        "tables": ["order_payments", "orders", "customers"],
        "operators": ["join", "order_limit"],
        "scope": "customer",
        "customer_unique_id": CUSTOMER_UNIQUE_ID,
    }
    sample.update(overrides)
    return sample


def test_customer_scope_accepts_bound_identity():
    assert validate_raw_samples([_customer_sample()]) == []


def test_customer_scope_requires_customer_unique_id():
    sample = _customer_sample()
    del sample["customer_unique_id"]
    issues = validate_raw_samples([sample])
    assert any("必须提供非空 customer_unique_id" in issue for issue in issues)


def test_global_scope_rejects_customer_unique_id():
    issues = validate_raw_samples([_clear_sample(customer_unique_id=CUSTOMER_UNIQUE_ID)])
    assert any("scope=global 不应设置 customer_unique_id" in issue for issue in issues)


def test_unknown_scope_rejected():
    issues = validate_raw_samples([_clear_sample(scope="tenant")])
    assert any("scope 必须是" in issue for issue in issues)


def test_customer_scope_requires_identity_in_gold_sql():
    sample = _customer_sample(gold_sql="SELECT count(*) AS n FROM orders")
    issues = validate_raw_samples([sample])
    assert any("gold_sql 必须包含绑定的 customer_unique_id" in issue for issue in issues)


def test_customer_scope_requires_identity_in_all_candidates():
    bound_sql = (
        "SELECT p.payment_type FROM order_payments p "
        "JOIN orders o ON o.order_id = p.order_id "
        "JOIN customers c ON c.customer_id = o.customer_id "
        f"WHERE c.customer_unique_id = '{CUSTOMER_UNIQUE_ID}' LIMIT 1"
    )
    sample = _customer_sample(
        id="ambiguous_101",
        category="ambiguous",
        ambiguity={
            "slot": "order_scope",
            "user_intent": "最近一单",
            "candidate_sqls": [
                bound_sql,
                "SELECT payment_type FROM order_payments LIMIT 1",
            ],
        },
        gold_sql=bound_sql,
    )
    issues = validate_raw_samples([sample])
    assert any("candidate_sqls 都必须包含绑定的 customer_unique_id" in issue for issue in issues)


def test_parse_sample_carries_scope():
    sample = parse_sample(_customer_sample())
    assert sample.scope == "customer"
    assert sample.customer_unique_id == CUSTOMER_UNIQUE_ID
    assert parse_sample(_clear_sample()).scope == "global"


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

    assert len(samples) >= 30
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
        "noise_band_pp": 150.0,
    }
    assert summary["by_category"]["edge"]["total"] == 1
    assert summary["by_split"]["dev"]["ex_rate"] == 0.5
    assert summary["by_difficulty"]["hard"]["execution_rate"] == 0.0
