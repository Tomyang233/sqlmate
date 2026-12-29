"""Build and activate versioned pgvector collections from frozen knowledge snapshots."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Literal

import psycopg
from openai import OpenAI, OpenAIError
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field
from typing_extensions import LiteralString, cast

from sqlmate.agent.knowledge_embeddings import DIMENSION, DISTANCE, IndexConfig, embed_texts
from sqlmate.settings import PROJECT_ROOT, Settings

MIGRATION = PROJECT_ROOT / "db/init/08_knowledge_index.sql"


class Source(BaseModel):
    path: str = Field(min_length=1)
    section: str = Field(min_length=1)
    anchor: str = Field(min_length=1)
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")


class Entry(BaseModel):
    id: str = Field(min_length=1)
    version: int = Field(gt=0, strict=True)
    type: Literal["metric", "relation", "pitfall"]
    applies_when: str = Field(min_length=1)
    body: str = Field(min_length=1)
    source: Source


class Snapshot(BaseModel):
    schema_version: Literal[1]
    snapshot_version: str = Field(min_length=1)
    entries: list[Entry] = Field(min_length=1)


def load_snapshot(path: Path, expected_sha256: str) -> Snapshot:
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != expected_sha256:
        raise ValueError("快照 SHA-256 不匹配")
    snapshot = Snapshot.model_validate_json(content)
    if len({entry.id for entry in snapshot.entries}) != len(snapshot.entries):
        raise ValueError("同一快照存在重复条目 ID")
    return snapshot


def embed_entries(client: OpenAI, model: str, entries: list[Entry]) -> list[str]:
    texts = [f"{entry.type}\n{entry.applies_when}\n{entry.body}" for entry in entries]
    return embed_texts(client, model, texts).vectors

def find_build(conn: psycopg.Connection[DictRow], sha256: str, config: IndexConfig) -> int | None:
    row = conn.execute(
        """
        SELECT id FROM knowledge.builds
        WHERE snapshot_sha256 = %s AND embedding_model = %s AND embedding_version = %s
          AND embedding_dim = %s AND distance_metric = %s
        """,
        (sha256, *config),
    ).fetchone()
    return row["id"] if row else None


def activate(conn: psycopg.Connection[DictRow], build_id: int, config: IndexConfig) -> None:
    with conn.transaction():
        build = conn.execute(
            """
            SELECT embedding_model, embedding_version, embedding_dim, distance_metric,
                   entry_count,
                   (SELECT count(*) FROM knowledge.entries WHERE build_id = builds.id) AS stored
            FROM knowledge.builds WHERE id = %s
            """,
            (build_id,),
        ).fetchone()
        if build is None:
            raise ValueError("找不到指定索引版本")
        expected = tuple(
            build[key]
            for key in ("embedding_model", "embedding_version", "embedding_dim", "distance_metric")
        )
        if expected != config:
            raise ValueError("索引的 embedding 模型、版本、维度或距离配置不匹配")
        if build["entry_count"] != build["stored"]:
            raise ValueError("索引条目不完整")
        conn.execute(
            """
            INSERT INTO knowledge.active_build (build_id) VALUES (%s)
            ON CONFLICT (singleton) DO UPDATE SET build_id = EXCLUDED.build_id
            """,
            (build_id,),
        )


def build_index(
    conn: psycopg.Connection[DictRow],
    snapshot: Snapshot,
    sha256: str,
    config: IndexConfig,
    client: OpenAI,
) -> int:
    existing = find_build(conn, sha256, config)
    if existing is not None:
        activate(conn, existing, config)
        return existing

    vectors = embed_entries(client, config[0], snapshot.entries)
    with conn.transaction():
        # Serialize publishing only. Provider requests do not hold database locks.
        conn.execute("SELECT pg_advisory_xact_lock(766269210)")
        build_id = find_build(conn, sha256, config)
        if build_id is None:
            build = conn.execute(
                """
                INSERT INTO knowledge.builds
                    (snapshot_version, snapshot_sha256, embedding_model, embedding_version,
                     embedding_dim, distance_metric, entry_count)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (snapshot.snapshot_version, sha256, *config, len(snapshot.entries)),
            ).fetchone()
            assert build is not None
            build_id = build["id"]
            with conn.cursor() as cursor:
                cursor.executemany(
                    """
                    INSERT INTO knowledge.entries
                        (build_id, entry_id, entry_version, document, embedding)
                    VALUES (%s, %s, %s, %s, %s::public.vector)
                    """,
                    [
                        (build_id, entry.id, entry.version, Jsonb(entry.model_dump()), vector)
                        for entry, vector in zip(snapshot.entries, vectors, strict=True)
                    ],
                )
        activate(conn, build_id, config)
    return build_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--env-file",
        type=Path,
        action="append",
        metavar="PATH",
        help="可信本地运行器的配置文件，可重复；后指定的文件覆盖先前的，内容不回显",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", parents=[common])
    commands.add_parser("status", parents=[common])
    build = commands.add_parser("build", parents=[common])
    build.add_argument("snapshot", type=Path)
    build.add_argument("--sha256", required=True)
    switch = commands.add_parser("activate", parents=[common])
    switch.add_argument("build_id", type=int)
    for command in (build, switch):
        command.add_argument("--model-version", required=True)
    args = parser.parse_args()

    dsn = os.environ.get("SQLMATE_KNOWLEDGE_DSN")
    if not dsn:
        parser.error("请通过环境变量注入 SQLMATE_KNOWLEDGE_DSN")

    try:
        # 连接级 row_factory 需要显式绑定行类型，否则存根会把连接推断为 Connection[TupleRow]。
        with psycopg.Connection[DictRow].connect(
            dsn, autocommit=True, row_factory=dict_row, connect_timeout=5,
        ) as conn:
            if args.command == "migrate":
                with conn.transaction():
                    # 迁移脚本内容来自冻结文件，存根要求 LiteralString 才接受非参数化查询。
                    conn.execute(cast(LiteralString, MIGRATION.read_text(encoding="utf-8")))
                return
            if args.command == "status":
                rows = conn.execute(
                    """
                    SELECT builds.*, active_build.build_id IS NOT NULL AS active
                    FROM knowledge.builds
                    LEFT JOIN knowledge.active_build ON active_build.build_id = builds.id
                    ORDER BY builds.id
                    """
                ).fetchall()
                print(json.dumps(rows, ensure_ascii=False, default=str))
                return

            env_files = list(args.env_file or [])
            missing = [str(path) for path in env_files if not path.is_file()]
            if missing:
                raise ValueError(f"配置文件不存在：{', '.join(missing)}")
            settings = Settings(_env_file=env_files or None)
            if not settings.embedding_model or not args.model_version.strip():
                raise ValueError("请设置 EMBEDDING_MODEL 并指定非空 --model-version")
            if settings.embedding_dim != DIMENSION:
                raise ValueError("EMBEDDING_DIM 必须为 4096")
            config = (settings.embedding_model, args.model_version, settings.embedding_dim, DISTANCE)
            if args.command == "activate":
                activate(conn, args.build_id, config)
                print(args.build_id)
                return

            snapshot = load_snapshot(args.snapshot, args.sha256)
            with OpenAI(
                base_url=settings.embedding_base_url or settings.llm_base_url,
                api_key=settings.resolve_embedding_api_key().get_secret_value(),
                timeout=settings.llm_timeout,
                max_retries=settings.llm_max_retries,
            ) as client:
                print(build_index(conn, snapshot, args.sha256, config, client))
    except OpenAIError as exc:
        parser.exit(1, f"embedding 请求失败（{type(exc).__name__}）\n")
    except psycopg.Error as exc:
        parser.exit(1, f"知识库数据库操作失败（{type(exc).__name__}，SQLSTATE={exc.sqlstate}）\n")
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
