"""裁决层真实样本回归：用 M0 已定性的样本防止比较器 / 归因行为漂移。

样本与预测 SQL 取自 M0 run（20261208T193512_dev_…_6873fa）的 items.jsonl，
只保留 3 条代表用例（1 条通过 + 2 条不同类型的语义失败），不复制全量产物。
"""

import os

import psycopg
import pytest

from sqlmate.evaluation.adjudication.attribution import attribute_semantic
from sqlmate.evaluation.adjudication.compare import compare_result_sets
from sqlmate.evaluation.dataset.dataset import EvalSample, load_samples
from sqlmate.execution.sandbox import execute_sql
from sqlmate.settings import PROJECT_ROOT

# 集成测试只认显式注入的 DSN，不读 .env、不回退占位符。
DSN = os.getenv("SQLMATE_DSN")
GOLD_PATH = PROJECT_ROOT / "data" / "eval" / "dev.json"


def _db_available() -> bool:
    if not DSN:
        return False
    try:
        with psycopg.connect(DSN, connect_timeout=2):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _db_available(), reason="SQLMATE_DSN 未注入或 PostgreSQL 不可用"
)

# (样本 id, M0 预测 SQL, 期望 EX, 期望归因标签)
CASES = [
    (
        "clear_001",
        "SELECT COUNT(*) FROM orders "
        "WHERE order_purchase_timestamp >= '2018-08-01' "
        "AND order_purchase_timestamp < '2018-09-01'",
        True,
        None,
    ),
    (
        "clear_009",
        "SELECT AVG(EXTRACT(EPOCH FROM (order_delivered_customer_date "
        "- order_purchase_timestamp)) / 86400.0) AS avg_delivery_days "
        "FROM orders WHERE order_status = 'delivered' "
        "AND order_delivered_customer_date IS NOT NULL "
        "AND order_purchase_timestamp IS NOT NULL",
        False,
        "wrong_filter",
    ),
    (
        "ambiguous_001",
        "SELECT COUNT(*) AS order_count FROM orders "
        "WHERE order_purchase_timestamp >= date_trunc('month', CURRENT_DATE) "
        "- INTERVAL '1 month' "
        "AND order_purchase_timestamp < date_trunc('month', CURRENT_DATE)",
        False,
        "wrong_time_basis",
    ),
]

SAMPLES: dict[str, EvalSample] = {sample.id: sample for sample in load_samples(GOLD_PATH)}


@pytest.mark.parametrize(("sample_id", "pred_sql", "expected_ex", "expected_label"), CASES)
def test_m0_sample_verdict_is_stable(sample_id, pred_sql, expected_ex, expected_label):
    sample = SAMPLES[sample_id]
    gold_result = execute_sql(sample.gold_sql)
    pred_result = execute_sql(pred_sql)
    assert gold_result.ok, gold_result.error_message
    assert pred_result.ok, pred_result.error_message

    comparison = compare_result_sets(
        gold_result.columns, gold_result.rows, pred_result.columns, pred_result.rows
    )
    assert comparison.equal is expected_ex
    if expected_label is None:
        return

    attribution = attribute_semantic(
        sample,
        pred_sql,
        pred_result=pred_result,
        compare_reason=comparison.reason,
        execute=execute_sql,
    )
    assert attribution.label == expected_label
