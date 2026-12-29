"""Bind knowledge retrieval to a turn and keep only verified provenance."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from time import perf_counter
from typing import Any

import psycopg
from openai import OpenAI, OpenAIError
from psycopg.rows import dict_row

from sqlmate.settings import Settings
from .knowledge_embeddings import DISTANCE
from .knowledge_retrieval import (
    KnowledgeCandidate,
    RetrievalConfig,
    RetrievalResult,
    read_active_build,
    retrieve_knowledge,
)

_FOOTER = re.compile(r"\n[ \t]*--[ \t]*knowledge[ \t]*:[ \t]*([^\r\n]*)\s*\Z", re.I)


@dataclass(frozen=True)
class TurnKnowledge:
    result: RetrievalResult
    latency_s: float = 0.0
    reused: bool = False

    def trace(self, citations: tuple[str, ...] = ()) -> dict[str, Any]:
        result = self.result

        def ref(entry: KnowledgeCandidate) -> str:
            return f"{entry.entry_id}@{entry.version}"

        return {
            "status": result.status,
            "reason": result.reason,
            "build_id": result.build_id,
            "candidates": [{"ref": ref(entry), "score": entry.score} for entry in result.candidates],
            "injected": [ref(entry) for entry in result.selected],
            "citations": list(citations),
            "context_token_upper_bound": result.context_token_upper_bound,
            "retrieval_latency_s": 0.0 if self.reused else round(self.latency_s, 6),
            "embedding_input_tokens": None if self.reused else result.embedding_input_tokens,
            "retrieval_reused": self.reused,
        }

    def extract_citations(self, raw: str) -> tuple[str, tuple[str, ...]]:
        footer = _FOOTER.search(raw)
        if footer is None:
            return raw, ()
        allowed = {f"{entry.entry_id}@{entry.version}" for entry in self.result.selected}
        requested = (ref.strip() for ref in footer.group(1).split(","))
        verified = tuple(dict.fromkeys(ref for ref in requested if ref in allowed))
        return raw[:footer.start()], verified


class KnowledgeLookup:
    def __init__(self, settings: Settings, config: RetrievalConfig = RetrievalConfig()) -> None:
        self.settings = settings
        self.dsn = (
            settings.sqlmate_knowledge_dsn.get_secret_value()
            if settings.sqlmate_knowledge_dsn else None
        )
        self.embedding = (
            settings.embedding_model or "", settings.embedding_model_version or "",
            settings.embedding_dim, DISTANCE,
        )
        self.config = config
        self.expected_build: tuple[int, str] | None = None
        self.pinned_unavailable = False

    def pin_run(self) -> dict[str, Any]:
        """Capture the active identity for run.json and reject mid-run index changes."""
        active = None
        if self.dsn:
            try:
                connect_kwargs: dict[str, Any] = {
                    "autocommit": True,
                    "row_factory": dict_row,
                    "connect_timeout": 5,
                    "options": "-c default_transaction_read_only=on -c statement_timeout=5000",
                }
                with psycopg.connect(self.dsn, **connect_kwargs) as conn:
                    active = read_active_build(conn)
            except psycopg.Error:
                pass
        if active is not None:
            self.expected_build = (active["id"], active["snapshot_sha256"])
        else:
            self.pinned_unavailable = True
        model, version, dimension, distance = self.embedding
        return {
            "active_build": active,
            "embedding_model": model,
            "embedding_version": version,
            "embedding_dim": dimension,
            "distance_metric": distance,
            "retrieval": asdict(self.config),
        }

    def __call__(self, question: str, clarification: str | None = None) -> TurnKnowledge:
        started = perf_counter()
        if self.pinned_unavailable or not self.dsn:
            result = RetrievalResult("fallback", "index_unavailable" if self.dsn else "index_unconfigured")
        else:
            try:
                with OpenAI(
                    base_url=self.settings.embedding_base_url or self.settings.llm_base_url,
                    api_key=self.settings.resolve_embedding_api_key().get_secret_value(),
                    timeout=self.settings.llm_timeout,
                    max_retries=self.settings.llm_max_retries,
                ) as client:
                    result = retrieve_knowledge(
                        self.dsn, client, self.embedding, question,
                        confirmed_conditions=(clarification,) if clarification else (),
                        config=self.config, expected_build=self.expected_build,
                    )
            except (OpenAIError, ValueError):
                result = RetrievalResult("fallback", "embedding_unavailable")
        return TurnKnowledge(result, perf_counter() - started)
