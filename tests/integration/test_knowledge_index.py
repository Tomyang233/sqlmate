"""Run with SQLMATE_KNOWLEDGE_TEST_DSN pointing to a disposable empty database."""

import hashlib
import os
from types import SimpleNamespace
from unittest.mock import Mock

import psycopg
import pytest
from psycopg.rows import dict_row

from scripts.build_knowledge_index import (
    DIMENSION,
    DISTANCE,
    MIGRATION,
    activate,
    build_index,
    embed_entries,
    load_snapshot,
)
from sqlmate.settings import PROJECT_ROOT


def frozen_snapshot():
    path = PROJECT_ROOT / "data/knowledge/olist-2026-12-20.1.json"
    sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    return load_snapshot(path, sha256), sha256


def test_embedding_dimension_rejected_before_writing():
    snapshot, _ = frozen_snapshot()
    client = Mock()
    client.embeddings.create.return_value = SimpleNamespace(
        data=[
            SimpleNamespace(index=index, embedding=[1.0])
            for index in range(len(snapshot.entries))
        ]
    )
    with pytest.raises(ValueError, match="4096"):
        embed_entries(client, "fixture-model", snapshot.entries)


def test_knowledge_index_acceptance():
    dsn = os.environ.get("SQLMATE_KNOWLEDGE_TEST_DSN")
    if not dsn:
        pytest.skip("requires a disposable PostgreSQL database with pgvector available")

    snapshot, sha256 = frozen_snapshot()
    config = ("fixture-model", "rev1", DIMENSION, DISTANCE)
    count = len(snapshot.entries)
    rows = [
        SimpleNamespace(index=index, embedding=[1.0] + [0.0] * (DIMENSION - 1))
        for index in range(count)
    ]
    client = Mock()
    client.embeddings.create.return_value = SimpleNamespace(data=list(reversed(rows)))

    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        assert conn.execute("SELECT to_regnamespace('knowledge') AS namespace").fetchone() == {
            "namespace": None
        }, "use a fresh disposable database"

        # Keep the database disposable and repeatable even after a failing assertion.
        with pytest.raises(TransactionProbeComplete), conn.transaction():
            conn.execute(MIGRATION.read_text(encoding="utf-8"))
            conn.execute(MIGRATION.read_text(encoding="utf-8"))
            original = build_index(conn, snapshot, sha256, config, client)
            assert build_index(conn, snapshot, sha256, config, client) == original
            client.embeddings.create.assert_called_once()
            assert conn.execute(
                """
                SELECT count(*) AS count, min(public.vector_dims(embedding)) AS dimension,
                       max(embedding OPERATOR(public.<=>) embedding) AS distance
                FROM knowledge.entries
                """
            ).fetchone() == {"count": count, "dimension": DIMENSION, "distance": 0.0}

            for incompatible in (
                ("different-model", "rev1", DIMENSION, DISTANCE),
                ("fixture-model", "rev2", DIMENSION, DISTANCE),
                ("fixture-model", "rev1", DIMENSION - 1, DISTANCE),
            ):
                with pytest.raises(ValueError, match="配置不匹配"):
                    activate(conn, original, incompatible)

            # The last insert is rejected by PostgreSQL's float32 vector storage.
            # Earlier inserts and the new manifest must roll back together.
            rows[-1].embedding[0] = 1e100
            new_config = ("fixture-model", "rev2", DIMENSION, DISTANCE)
            with pytest.raises(psycopg.DataError):
                build_index(conn, snapshot, sha256, new_config, client)
            assert conn.execute("SELECT count(*) AS count FROM knowledge.builds").fetchone() == {
                "count": 1
            }
            assert conn.execute("SELECT build_id FROM knowledge.active_build").fetchone() == {
                "build_id": original
            }

            rows[-1].embedding[0] = 1.0
            replacement = build_index(conn, snapshot, sha256, new_config, client)
            assert replacement != original
            assert conn.execute("SELECT build_id FROM knowledge.active_build").fetchone() == {
                "build_id": replacement
            }
            activate(conn, original, config)
            assert conn.execute("SELECT build_id FROM knowledge.active_build").fetchone() == {
                "build_id": original
            }
            raise TransactionProbeComplete


class TransactionProbeComplete(Exception):
    """Roll back all changes after the acceptance assertions."""
