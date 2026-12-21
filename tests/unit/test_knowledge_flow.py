import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from sqlmate.agent.clarify import loop
from sqlmate.agent.clarify.detect import DetectionResult
from sqlmate.agent.generate import generate_sql
from sqlmate.agent.knowledge_context import TurnKnowledge
from sqlmate.agent.knowledge_retrieval import (
    KnowledgeCandidate,
    RetrievalConfig,
    RetrievalResult,
    select_knowledge,
)
from sqlmate.evaluation import runner, single_case
from sqlmate.execution.sandbox import SandboxResult
from sqlmate.orchestration.state import decode_first, encode_first
from sqlmate.settings import Settings


def hit(*ids):
    candidates = tuple(KnowledgeCandidate(i, 1, 0.9, "金额口径", "按最终确认的字段统计") for i in ids)
    return TurnKnowledge(select_knowledge(5, candidates, RetrievalConfig()), 0.01)


def sql_model(*output):
    return SimpleNamespace(invoke=Mock(side_effect=[SimpleNamespace(content=value) for value in output]))


@pytest.mark.parametrize("status, reason", [("miss", None), ("fallback", "index_unavailable")])
def test_empty_knowledge_keeps_v1_model_messages(status, reason):
    baseline = sql_model("SELECT 1")
    experiment = sql_model("SELECT 1")
    generate_sql("问题", baseline, business_semantics=True)
    result = generate_sql(
        "问题", experiment, business_semantics=True,
        knowledge=TurnKnowledge(RetrievalResult(status, reason)),
    )
    assert baseline.invoke.call_args == experiment.invoke.call_args
    assert result.sql == "SELECT 1"
    assert result.knowledge["status"] == status
    assert result.knowledge["reason"] == reason
    assert result.knowledge["citations"] == []


def test_grounded_clarification_survives_checkpoint_and_executes_clean_sql(monkeypatch):
    goods, paid = "metric.merchandise-amount", "metric.payment-amount"
    lookup = Mock(side_effect=[hit(goods, paid), hit(paid)])
    model = sql_model(
        "SELECT 1\n-- knowledge: metric.merchandise-amount@1, fabricated@1",
        "SELECT 2\n-- knowledge: metric.payment-amount@1, metric.merchandise-amount@1, metric.payment-amount@2",
    )
    sandbox = Mock(return_value=SandboxResult(ok=True))
    monkeypatch.setattr(loop, "execute_sql", sandbox)
    first = loop.run_first_turn(
        "金额是多少？", sql_model=model, knowledge_lookup=lookup,
        detection=DetectionResult(slot="amount_basis", divergent=True, reason="divergent"),
    )
    assert first.question is not None
    assert first.turn.knowledge["citations"] == [f"{goods}@1"]
    assert first.turn.knowledge["option_citations"] == {
        "item_price": [f"{goods}@1"], "payment_value": [f"{paid}@1"],
    }
    restored = decode_first(json.loads(json.dumps(encode_first(first, phases=()))))
    assert restored.question.options[1].sources == (f"{paid}@1",)
    assert model.invoke.call_count == 1

    result = loop.continue_after_choice(
        "金额是多少？", restored, "payment_value", sql_model=model, knowledge_lookup=lookup,
    )
    assert result.final_sql == "SELECT 2"
    assert result.turns[1].knowledge["citations"] == [f"{paid}@1"]
    confirmed = lookup.call_args.args[1]
    assert "用户最新回答：支付金额" in confirmed
    messages = model.invoke.call_args.args[0]
    assert "### Schema" in messages[1].content
    assert f"[{paid}@1]" in messages[1].content
    assert f"[{goods}@1]" not in messages[1].content
    assert [call.args for call in sandbox.call_args_list] == [("SELECT 1",), ("SELECT 2",)]


def test_eval_records_run_identity_and_verified_attempt(tmp_path, monkeypatch):
    entry = "metric.customer-count"
    lookup = Mock(return_value=hit(entry))
    lookup.pin_run.return_value = {"active_build": {"id": 5, "snapshot_sha256": "fixture"}, "retrieval": {"min_similarity": 0.50}}
    monkeypatch.setattr(runner, "KnowledgeLookup", lambda settings, config: lookup if config.min_similarity == 0.50 else None)
    monkeypatch.setattr(runner, "get_settings", lambda: Settings(_env_file=None, llm_model="fixture"))
    monkeypatch.setattr(runner, "create_chat_model", lambda **kwargs: sql_model(f"SELECT 1\n-- knowledge: {entry}@1"))
    sandbox = Mock(return_value=SandboxResult(ok=True, columns=["n"], rows=[(1,)], row_count=1))
    monkeypatch.setattr(single_case, "execute_sql", sandbox)

    dataset = tmp_path / "fixture.json"
    dataset.write_text(json.dumps([{
        "id": "clear_001", "question": "多少顾客？", "gold_sql": "SELECT 1",
        "category": "clear", "difficulty": "simple", "split": "dev", "scope": "global",
        "tables": [], "operators": [],
    }]))
    run_dir = tmp_path / "run"
    rag_pair = {"id": "fixture-pair", "knowledge": lookup.pin_run.return_value}
    runner.evaluate_file(
        dataset, stage="v2-rag", run_dir=run_dir, business_semantics=True, rag_pair=rag_pair,
    )

    meta = json.loads((run_dir / "run.json").read_text())
    assert meta["knowledge"]["active_build"]["id"] == 5
    assert meta["rag_pair_id"] == "fixture-pair"
    item = json.loads((run_dir / "items.jsonl").read_text())
    assert item["pair_wall_s"] > 0
    assert item["attempts"][0]["knowledge"]["citations"] == [f"{entry}@1"]
    assert item["attempts"][0]["knowledge"]["retrieval_latency_s"] == 0.01
    assert [call.args for call in sandbox.call_args_list] == [("SELECT 1",), ("SELECT 1",)]

    lookup.pin_run.return_value = {"active_build": {"id": 6}}
    with pytest.raises(ValueError, match="RAG"):
        runner.evaluate_file(
            dataset, stage="v2-rag", run_dir=run_dir, resume=True,
            business_semantics=True, rag_pair=rag_pair,
        )
