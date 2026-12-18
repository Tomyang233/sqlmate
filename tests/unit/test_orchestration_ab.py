"""阶段 7.3 双实现 A/B 脚本的纯函数：P95、等价性、恢复正确率与报告结构。"""

from __future__ import annotations

from sqlmate.agent.clarify.loop import TERM_CLARIFIED, TERM_NO_CLARIFY, ClarifyResult, ClarifyTurn
from sqlmate.agent.state import AgentPhase
from sqlmate.evaluation.dataset.dataset import EvalSample
from scripts.orchestration_ab import (
    SideRun,
    _pair_record,
    _rate,
    _select_samples,
    _signature,
    build_report,
    p95,
)


def _turn(turn: int, sql: str, *, answer: str | None = None, tokens: int = 10) -> ClarifyTurn:
    return ClarifyTurn(
        turn=turn,
        asked_slot=None if answer is None else "sales_amount",
        options=(),
        answer=answer,
        sql=sql,
        execution_ok=True,
        ex=None,
        error_code=None,
        latency_s=0.1,
        tokens={"input_tokens": tokens, "output_tokens": 0, "total_tokens": tokens},
    )


def _result(*turns: ClarifyTurn, reason: str = TERM_NO_CLARIFY) -> ClarifyResult:
    return ClarifyResult(
        question="q",
        turns=turns,
        final_turn=turns[-1].turn,
        detection=None,
        business_semantics=True,
        max_turns=2,
        terminated_reason=reason,
        state_history=(AgentPhase.GENERATING, AgentPhase.EXECUTING, AgentPhase.FINISHED),
    )


def _sample(sample_id: str = "C001") -> EvalSample:
    return EvalSample(
        id=sample_id,
        question="各品类销售额",
        gold_sql="SELECT 1",
        category="clear",
        split="dev",
    )


def test_p95_returns_none_for_empty_and_nearest_rank_otherwise():
    assert p95([]) is None
    assert p95([0.5]) == 0.5
    values = [float(i) for i in range(1, 21)]
    assert p95(values) == 19.0  # 20 个样本的最近秩 P95 落在第 19 个


def test_signature_covers_final_sql_turns_and_state_history():
    a = _result(_turn(1, "SELECT 1"))
    b = _result(_turn(1, "SELECT 1"))
    c = _result(_turn(1, "SELECT 2"))
    assert _signature(a) == _signature(b)
    assert _signature(a) != _signature(c)


def test_pair_record_marks_equivalent_and_reused_first_turn():
    memory = _result(_turn(1, "SELECT 1"), _turn(2, "SELECT 2", answer="goods_only"),
                     reason=TERM_CLARIFIED)
    graph = _result(_turn(1, "SELECT 1"), _turn(2, "SELECT 2", answer="goods_only"),
                    reason=TERM_CLARIFIED)
    record = _pair_record(
        _sample(),
        SideRun(memory, 1.0),
        SideRun(graph, 1.2, resumed=True, option_id="goods_only"),
    )
    assert record["equivalent"] is True
    assert record["first_turn_reused"] is True
    assert record["recovery_ok"] is True


def test_pair_record_flags_regenerated_first_turn_as_not_reused():
    memory = _result(_turn(1, "SELECT 1", tokens=10), _turn(2, "SELECT 2", answer="goods_only"),
                     reason=TERM_CLARIFIED)
    graph = _result(_turn(1, "SELECT 1", tokens=99), _turn(2, "SELECT 2", answer="goods_only"),
                    reason=TERM_CLARIFIED)
    record = _pair_record(
        _sample(),
        SideRun(memory, 1.0),
        SideRun(graph, 1.2, resumed=True, option_id="goods_only"),
    )
    assert record["equivalent"] is True
    assert record["first_turn_reused"] is False
    assert record["recovery_ok"] is False


def test_pair_record_handles_errors_without_raising():
    record = _pair_record(
        _sample("E001"),
        SideRun(None, 0.1, error="RuntimeError: boom"),
        SideRun(_result(_turn(1, "SELECT 1")), 0.2),
    )
    assert record["equivalent"] is False
    assert record["recovery_ok"] is False


def test_rate_excludes_samples_with_errors():
    records = [
        {"memory": {"error": None}, "graph": {"error": None}, "equivalent": True},
        {"memory": {"error": None}, "graph": {"error": None}, "equivalent": False},
        {"memory": {"error": "boom"}, "graph": {"error": None}, "equivalent": True},
    ]
    assert _rate(records, "equivalent") == 0.5
    assert _rate([], "equivalent") is None


def test_build_report_records_versions_sample_count_and_boundary(monkeypatch):
    from sqlmate.settings import Settings

    settings = Settings(llm_model="m", llm_fast_model="f")
    samples = [_sample("C001"), _sample("C002")]
    records = [
        _pair_record(
            samples[0],
            SideRun(_result(_turn(1, "SELECT 1")), 0.4),
            SideRun(_result(_turn(1, "SELECT 1")), 0.6),
        )
    ]
    report = build_report(settings, samples, records)

    assert report["sample_count"] == 2
    assert report["sample_ids"] == ["C001", "C002"]
    assert report["split"] == "dev"
    assert report["equivalence_rate"] == 1.0
    assert report["p95_latency_s"]["graph"] == 0.6
    assert report["tokens"]["memory_total"] > 0
    assert report["dependencies"]["langgraph"] != ""
    assert "不计算 EX" in report["boundary"]


def test_select_samples_rejects_dataset_without_dev(tmp_path):
    payload = [
        {
            "id": "T001",
            "question": "q",
            "gold_sql": "SELECT 1",
            "category": "clear",
            "split": "test",
        }
    ]
    path = tmp_path / "only_test.json"
    path.write_text(__import__("json").dumps(payload), encoding="utf-8")

    try:
        _select_samples(path, None)
    except SystemExit as exc:
        assert "dev" in str(exc)
    else:  # pragma: no cover - 明确失败信息
        raise AssertionError("只含 test 的数据集必须拒绝")
