"""Read-only lookup of the active business knowledge build."""

from dataclasses import dataclass, replace
from typing import Any, Literal

import psycopg
from openai import OpenAI, OpenAIError
from psycopg.rows import dict_row

from sqlmate.agent.knowledge_embeddings import DISTANCE, DIMENSION, IndexConfig, embed_texts


@dataclass(frozen=True)
class RetrievalConfig:
    top_k: int = 4
    min_similarity: float = 0.55
    max_context_tokens: int = 1200

    def __post_init__(self) -> None:
        if self.top_k < 1 or self.max_context_tokens < 0 or not 0 <= self.min_similarity <= 1:
            raise ValueError("invalid knowledge retrieval configuration")


@dataclass(frozen=True)
class KnowledgeCandidate:
    entry_id: str
    version: int
    score: float
    applies_when: str
    body: str

    def render(self) -> str:
        return f"[{self.entry_id}@{self.version}] {self.applies_when}\n{self.body}"


@dataclass(frozen=True)
class RetrievalResult:
    status: Literal["hit", "miss", "fallback"]
    reason: str | None = None
    build_id: int | None = None
    candidates: tuple[KnowledgeCandidate, ...] = ()
    selected: tuple[KnowledgeCandidate, ...] = ()
    context: str = ""
    embedding_input_tokens: int | None = None

    @property
    def context_token_upper_bound(self) -> int:
        # Conservative for byte-based tokenizers. Counts the exact rendered text.
        return len(self.context.encode("utf-8"))


def select_knowledge(
    build_id: int, candidates: tuple[KnowledgeCandidate, ...], config: RetrievalConfig
) -> RetrievalResult:
    ranked = tuple(sorted(candidates, key=lambda item: (-item.score, item.entry_id))[:config.top_k])
    selected = []
    parts = []
    remaining = config.max_context_tokens
    for candidate in ranked:
        if candidate.score < config.min_similarity:
            break
        part = candidate.render()
        cost = len(part.encode("utf-8")) + (2 if parts else 0)
        if cost <= remaining:
            selected.append(candidate)
            parts.append(part)
            remaining -= cost
    return RetrievalResult(
        status="hit" if selected else "miss",
        build_id=build_id,
        candidates=ranked,
        selected=tuple(selected),
        context="\n\n".join(parts),
    )


def read_active_build(conn: psycopg.Connection[Any]) -> dict[str, Any] | None:
    return conn.execute(
        """
        SELECT builds.id, snapshot_version, snapshot_sha256, embedding_model,
               embedding_version, embedding_dim, distance_metric
        FROM knowledge.active_build
        JOIN knowledge.builds ON builds.id = active_build.build_id
        """
    ).fetchone()


def retrieve_knowledge(
    dsn: str | None,
    client: OpenAI,
    embedding: IndexConfig,
    question: str,
    *,
    confirmed_conditions: tuple[str, ...] = (),
    config: RetrievalConfig = RetrievalConfig(),
    expected_build: tuple[int, str] | None = None,
) -> RetrievalResult:
    """Only confirmed conditions are appended. An empty context keeps the v1 path."""
    if not dsn:
        return RetrievalResult("fallback", "index_unconfigured")
    model, version, dimension, distance = embedding
    if not model or not version or dimension != DIMENSION or distance != DISTANCE:
        return RetrievalResult("fallback", "index_incompatible")

    embedding_input_tokens = None
    # 行工厂按连接设置，连接的行类型由它决定；psycopg 存根不按 row_factory 反推泛型参数，
    # 因此单独收集连接参数，读取口统一按 ``Connection[Any]`` 声明（见 read_active_build）。
    connect_kwargs: dict[str, Any] = {
        "autocommit": True,
        "row_factory": dict_row,
        "connect_timeout": 5,
        "options": "-c default_transaction_read_only=on -c statement_timeout=5000",
    }
    try:
        with psycopg.connect(dsn, **connect_kwargs) as conn:
            active = read_active_build(conn)
            if active is None:
                return RetrievalResult("fallback", "index_missing")
            build_id = active["id"]
            if expected_build is not None and expected_build != (build_id, active["snapshot_sha256"]):
                return RetrievalResult("fallback", "index_changed", build_id)
            if (
                active["embedding_model"], active["embedding_version"],
                active["embedding_dim"], active["distance_metric"],
            ) != embedding:
                return RetrievalResult("fallback", "index_incompatible", build_id)

            query = "\n".join((question, *confirmed_conditions))
            try:
                batch = embed_texts(client, model, [query])
                (vector,) = batch.vectors
                embedding_input_tokens = batch.input_tokens
            except OpenAIError:
                return RetrievalResult("fallback", "embedding_unavailable", build_id)
            except ValueError:
                return RetrievalResult("fallback", "embedding_invalid", build_id)

            # 连接级 row_factory 让行本身就是字典，但存根只看到 TupleRow；按字典行消费。
            rows: list[Any] = conn.execute(
                """
                SELECT entry_id, entry_version, document,
                       1 - (embedding OPERATOR(public.<=>) %s::public.vector) AS score
                FROM knowledge.entries
                WHERE build_id = %s
                ORDER BY score DESC, entry_id COLLATE "C" ASC
                LIMIT %s
                """,
                (vector, build_id, config.top_k),
            ).fetchall()
    except (psycopg.errors.UndefinedTable, psycopg.errors.InvalidSchemaName):
        return RetrievalResult("fallback", "index_missing")
    except psycopg.Error:
        return RetrievalResult("fallback", "index_unavailable", embedding_input_tokens=embedding_input_tokens)

    candidates = tuple(
        KnowledgeCandidate(
            row["entry_id"], row["entry_version"], row["score"],
            row["document"]["applies_when"], row["document"]["body"],
        )
        for row in rows
    )
    return replace(
        select_knowledge(build_id, candidates, config), embedding_input_tokens=embedding_input_tokens
    )
