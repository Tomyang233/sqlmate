import os

import psycopg
import pytest

from sqlmate.evaluation.dataset.dataset import EvalSample
from sqlmate.evaluation.dataset.validate import check_sample
from sqlmate.settings import get_settings

DSN = os.getenv("SQLMATE_DSN") or get_settings().sqlmate_dsn


def _db_available() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=2):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _db_available(), reason="PostgreSQL 不可用")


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
