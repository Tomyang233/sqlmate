import json

from scripts import calibrate_rag_threshold as threshold
from sqlmate.agent.knowledge_context import TurnKnowledge
from sqlmate.agent.knowledge_retrieval import KnowledgeCandidate, RetrievalConfig, select_knowledge


def test_smallest_stricter_passing_threshold_uses_only_frozen_probes(tmp_path, monkeypatch):
    suite = json.loads(threshold.PROBES.read_text())
    probes = {(probe["question"], probe.get("confirmed")): probe for probe in suite["probes"]}
    seen = []
    knowledge = {"retrieval": {"top_k": 4, "min_similarity": 0.50, "max_context_tokens": 1200}}

    class Lookup:
        def __init__(self, settings, config):
            assert config == RetrievalConfig(min_similarity=0.50)

        def pin_run(self):
            return knowledge

        def __call__(self, question, confirmed):
            seen.append((question, confirmed))
            expected = probes[(question, confirmed)]["expect"]
            entry = KnowledgeCandidate(expected or "irrelevant", 1, 0.63 if expected else 0.57, "条件", "规则")
            return TurnKnowledge(select_knowledge(1, (entry,), RetrievalConfig()))

    monkeypatch.setattr(threshold, "KnowledgeLookup", Lookup)
    output = tmp_path / "probes.json"
    result = threshold.calibrate(None, knowledge, output)
    assert result["selected"] == 0.60
    assert len(seen) == len(probes) == 10
    assert [trial["passed"] for trial in result["trials"][:4]] == [False, False, True, False]

    assert threshold.calibrate(None, knowledge, output) == result
    assert len(seen) == 10
