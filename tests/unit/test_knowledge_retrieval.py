from types import SimpleNamespace
from unittest.mock import Mock

import psycopg

from sqlmate.agent.knowledge_embeddings import DIMENSION, DISTANCE
from sqlmate.agent.knowledge_retrieval import (
    KnowledgeCandidate,
    RetrievalConfig,
    retrieve_knowledge,
    select_knowledge,
)

EMBEDDING = ("model", "rev1", DIMENSION, DISTANCE)


def candidate(entry_id, score=0.8, body="规则"):
    return KnowledgeCandidate(entry_id, 1, score, "条件", body)


def test_ties_are_ordered_by_entry_id_before_top_k():
    items = (candidate("z"), candidate("a"), candidate("b"))
    result = select_knowledge(1, items, RetrievalConfig(top_k=2))
    assert [item.entry_id for item in result.selected] == ["a", "b"]


def test_exact_rendered_budget_includes_separator_and_utf8():
    first = candidate("a")
    second = candidate("b")
    budget = len((first.render() + "\n\n" + second.render()).encode())
    items = (first, second)
    exact = select_knowledge(1, items, RetrievalConfig(max_context_tokens=budget))
    assert exact.context_token_upper_bound == budget
    limited = select_knowledge(1, items, RetrievalConfig(max_context_tokens=budget - 1))
    assert limited.selected == (first,)
    assert select_knowledge(1, items, RetrievalConfig(max_context_tokens=0)).status == "miss"


def test_confirmed_conditions_and_unrelated_miss(monkeypatch):
    client = Mock()
    client.embeddings.create.return_value = SimpleNamespace(
        data=[SimpleNamespace(index=0, embedding=[1.0] + [0.0] * (DIMENSION - 1))]
    )
    connection = Mock()
    connection.execute.return_value.fetchone.return_value = dict(
        id=1, embedding_model=EMBEDDING[0], embedding_version=EMBEDDING[1],
        embedding_dim=DIMENSION, distance_metric=DISTANCE,
    )
    connection.execute.return_value.fetchall.return_value = [
        dict(entry_id="weak", entry_version=1, score=0.49,
             document={"applies_when": "条件", "body": "规则"})
    ]
    connector = Mock()
    connector.return_value.__enter__ = Mock(return_value=connection)
    connector.return_value.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(psycopg, "connect", connector)

    result = retrieve_knowledge(
        "fixture", client, EMBEDDING, "用户问题", confirmed_conditions=("确认条件",)
    )
    client.embeddings.create.assert_called_once_with(model="model", input=["用户问题\n确认条件"])
    assert (result.status, result.reason, result.context) == ("miss", None, "")
    assert result.candidates[0].entry_id == "weak"

    connection.execute.return_value.fetchone.return_value["embedding_version"] = "old"
    result = retrieve_knowledge("fixture", client, EMBEDDING, "用户问题")
    assert (result.status, result.reason, result.context) == ("fallback", "index_incompatible", "")
    assert client.embeddings.create.call_count == 1

    connection.execute.return_value.fetchone.return_value = None
    result = retrieve_knowledge("fixture", client, EMBEDDING, "用户问题")
    assert (result.status, result.reason) == ("fallback", "index_missing")


def test_connection_failure_is_a_fallback(monkeypatch):
    client = Mock()
    monkeypatch.setattr(psycopg, "connect", Mock(side_effect=psycopg.OperationalError))
    result = retrieve_knowledge("fixture", client, EMBEDDING, "用户问题")
    assert (result.status, result.reason, result.context) == ("fallback", "index_unavailable", "")
    client.embeddings.create.assert_not_called()


def test_default_threshold_rejects_weak_candidates():
    result = select_knowledge(1, (candidate("weak", 0.54), candidate("boundary", 0.55)), RetrievalConfig())
    assert tuple(item.entry_id for item in result.selected) == ("boundary",)
