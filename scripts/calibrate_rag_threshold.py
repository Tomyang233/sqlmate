"""Select the smallest stricter threshold passing all frozen independent probes."""

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from sqlmate.agent.knowledge_context import KnowledgeLookup
from sqlmate.agent.knowledge_retrieval import RetrievalConfig, select_knowledge
from sqlmate.settings import PROJECT_ROOT, Settings

PROBES = PROJECT_ROOT / "data/knowledge/retrieval-probes-v2.json"
PROBE_SHA256 = "ceb17f5e6acea6b8bb006583d55b8dc650b4919da4fef098ec6eddd0e442c0cb"


def calibrate(
    settings: Settings, knowledge: dict[str, Any], output: Path,
) -> dict[str, Any]:
    content = PROBES.read_bytes()
    if hashlib.sha256(content).hexdigest() != PROBE_SHA256:
        raise ValueError("独立检索探针与冻结 SHA-256 不一致")
    suite = json.loads(content)
    identity = {
        "probe_sha256": PROBE_SHA256,
        "knowledge": knowledge,
    }
    if output.exists():
        recorded = json.loads(output.read_text(encoding="utf-8"))
        if recorded["identity"] != identity:
            raise ValueError("冻结探针或索引已变化，请使用新实验目录")
        return recorded

    config = RetrievalConfig(**knowledge["retrieval"])
    if config.top_k != 4 or config.min_similarity != 0.50:
        raise ValueError("阈值实验要求原始 top_k=4、min_similarity=0.50")
    lookup = KnowledgeLookup(settings, config)
    if lookup.pin_run() != knowledge:
        raise ValueError("活动索引与原始 RAG 配置不一致")
    observed = []
    for probe in suite["probes"]:
        result = lookup(probe["question"], probe.get("confirmed")).result
        if result.status == "fallback":
            raise ValueError(f"探针 {probe['id']} 回退（{result.reason}），无法校准")
        observed.append((probe, result))

    trials = []
    for threshold in suite["thresholds"]:
        trial = replace(config, min_similarity=threshold)
        cases = []
        for probe, result in observed:
            selected = select_knowledge(result.build_id, result.candidates, trial).selected
            ids = [entry.entry_id for entry in selected]
            expected = probe["expect"]
            cases.append({
                "id": probe["id"], "expected": expected, "selected": ids,
                "passed": expected in ids if expected is not None else not ids,
            })
        trials.append({"threshold": threshold, "passed": all(case["passed"] for case in cases), "cases": cases})

    selected = next((trial["threshold"] for trial in trials if trial["threshold"] > 0.50 and trial["passed"]), None)
    record = {
        "identity": identity,
        "selected": selected,
        "trials": trials,
        "candidates": {
            probe["id"]: [{"id": entry.entry_id, "version": entry.version, "score": entry.score}
                          for entry in result.candidates]
            for probe, result in observed
        },
    }
    with output.open("x", encoding="utf-8") as handle:
        json.dump(record, handle, ensure_ascii=False, indent=2)
    return record
