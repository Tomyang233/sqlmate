"""Shared embedding contract for offline builds and runtime knowledge retrieval."""

import json
import math
from dataclasses import dataclass

from openai import OpenAI

DIMENSION = 4096
DISTANCE = "cosine"
IndexConfig = tuple[str, str, int, str]


@dataclass(frozen=True)
class EmbeddingBatch:
    vectors: list[str]
    input_tokens: int | None


def embed_texts(client: OpenAI, model: str, texts: list[str]) -> EmbeddingBatch:
    response = client.embeddings.create(model=model, input=texts)
    rows = sorted(response.data, key=lambda row: row.index)
    if [row.index for row in rows] != list(range(len(texts))):
        raise ValueError("embedding 返回的条目索引不完整或重复")

    vectors = []
    for row in rows:
        values = row.embedding
        if (
            len(values) != DIMENSION
            or any(not math.isfinite(value) for value in values)
            or not any(values)
        ):
            raise ValueError("embedding 必须是非零、有限的 4096 维向量")
        vectors.append(json.dumps(values, allow_nan=False, separators=(",", ":")))
    usage = getattr(response, "usage", None)
    return EmbeddingBatch(vectors, getattr(usage, "prompt_tokens", None))
