from sqlmate.agent.generate import extract_sql
from sqlmate.evaluation.summary import summarize


def test_extract_plain_sql():
    assert extract_sql("SELECT 1") == "SELECT 1"


def test_extract_sql_from_fence():
    text = "```sql\nSELECT count(*) FROM orders;\n```"
    assert extract_sql(text) == "SELECT count(*) FROM orders"


def test_extract_sql_with_explanation():
    text = "这是查询：\nSELECT 1"
    assert extract_sql(text) == "SELECT 1"


def test_extract_sql_keeps_with():
    text = "```\nWITH t AS (SELECT 1) SELECT * FROM t\n```"
    assert extract_sql(text) == "WITH t AS (SELECT 1) SELECT * FROM t"


def test_summarize_rates():
    from sqlmate.evaluation.results import EvalItem

    results = [
        EvalItem(id="a", question="", gold_sql="", execution_ok=True, ex=True, latency_s=1.0),
        EvalItem(id="b", question="", gold_sql="", execution_ok=True, ex=False, latency_s=2.0),
        EvalItem(id="c", question="", gold_sql="", execution_ok=False, ex=False, latency_s=3.0, error_code="syntax_error"),
    ]
    summary = summarize(results)
    assert summary["total"] == 3
    assert summary["ex"] == 1
    assert summary["execution_ok"] == 2
    assert summary["errors"] == {"syntax_error": 1}


def test_summarize_token_totals():
    from sqlmate.evaluation.results import EvalItem

    results = [
        EvalItem(
            id="a",
            question="",
            gold_sql="",
            execution_ok=True,
            ex=True,
            tokens={"input_tokens": 10, "output_tokens": 2, "total_tokens": 12},
        ),
        EvalItem(id="b", question="", gold_sql="", execution_ok=True, ex=False, tokens=None),
    ]
    summary = summarize(results)
    assert summary["tokens"] == {
        "input_tokens": 10,
        "output_tokens": 2,
        "total_tokens": 12,
        "items": 1,
    }
