"""Frozen semantic probes for an already built, isolated knowledge index."""

import os

import pytest
from openai import OpenAI

from sqlmate.agent.knowledge_embeddings import DISTANCE
from sqlmate.agent.knowledge_retrieval import retrieve_knowledge
from sqlmate.settings import Settings

RELATED = (
    ("不同订单里出现的同一位顾客，计算顾客总人数时如何去重？", "metric.customer-count"),
    ("一张订单有多次付款，如何统计实际支付总额？", "metric.payment-amount"),
    ("给顾客补充地理信息时，邮政编码前缀会造成重复吗？", "pitfall.geolocation-fanout"),
)
UNRELATED = (
    "用三句话解释月食是怎么形成的。",
    "给我一份适合初学者的钢琴练习计划。",
    "写一首关于海边日出的五言绝句。",
)


@pytest.fixture
def retrieval():
    dsn = os.environ.get("SQLMATE_KNOWLEDGE_PROBE_DSN")
    version = os.environ.get("SQLMATE_KNOWLEDGE_PROBE_MODEL_VERSION")
    if not dsn or not version:
        pytest.skip("requires an isolated, prebuilt index and an explicit model revision")
    settings = Settings(_env_file=None)
    assert settings.embedding_model
    embedding = (settings.embedding_model, version, settings.embedding_dim, DISTANCE)
    with OpenAI(
        base_url=settings.embedding_base_url or settings.llm_base_url,
        api_key=settings.resolve_embedding_api_key().get_secret_value(),
        timeout=settings.llm_timeout,
        max_retries=settings.llm_max_retries,
    ) as client:
        yield lambda question: retrieve_knowledge(dsn, client, embedding, question)


@pytest.mark.parametrize(("question", "expected"), RELATED)
def test_related_probe(retrieval, question, expected):
    result = retrieval(question)
    assert result.status == "hit", (result.status, result.reason)
    assert expected in {item.entry_id for item in result.selected}


@pytest.mark.parametrize("question", UNRELATED)
def test_unrelated_probe(retrieval, question):
    result = retrieval(question)
    assert (result.status, result.reason) == ("miss", None)
