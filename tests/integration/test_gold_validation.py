import os

import psycopg
import pytest

from sqlmate.evaluation.dataset.dataset import EvalSample
from sqlmate.evaluation.dataset.validate import check_sample

# 集成测试只认显式注入的 DSN，不读 .env、不回退占位符。
DSN = os.getenv("SQLMATE_DSN")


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


def test_executable_gold_passes():
    check = check_sample(
        EvalSample(id="ok", question="订单数", gold_sql="SELECT count(*) AS n FROM orders")
    )
    assert check.ok, check.reasons
    assert check.row_count == 1
    assert len(check.result_hash) == 16


def test_truncated_gold_fails():
    check = check_sample(
        EvalSample(id="big", question="全量地理坐标", gold_sql="SELECT * FROM geolocation")
    )
    assert not check.ok
    assert any("截断" in reason for reason in check.reasons)


def test_invalid_gold_fails():
    check = check_sample(
        EvalSample(id="bad", question="错误列", gold_sql="SELECT not_a_column FROM orders")
    )
    assert not check.ok
    assert any("column_not_found" in reason for reason in check.reasons)
