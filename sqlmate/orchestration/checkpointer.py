"""PG checkpointer 工厂、就绪探针与会话过期清理（阶段 7.3）。

表结构由 ``db/init/07_session_state.sql`` 预先创建。会话可写账号没有建表权限，
因此这里**不调用** ``setup()``（其 ``CREATE TABLE IF NOT EXISTS`` 也需要 schema
的 CREATE 权限），只校验迁移版本；版本不匹配说明依赖升级引入了新迁移，
必须先更新建表脚本，而不是让运行账号静默改表。
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver

SESSION_SCHEMA = "session_state"
# 与 db/init/07_session_state.sql 登记的迁移版本一致（上游 MIGRATIONS v0..v9）。
EXPECTED_MIGRATION_VERSION = 9

# 以每个 thread 最新 checkpoint 的时间判定过期，过期则整线程清掉三张表。
_PRUNE_SQL = f"""
WITH expired AS (
    SELECT thread_id
    FROM {SESSION_SCHEMA}.checkpoints
    GROUP BY thread_id
    HAVING max((checkpoint->>'ts')::timestamptz) < now() - make_interval(secs => %s)
), del_writes AS (
    DELETE FROM {SESSION_SCHEMA}.checkpoint_writes
    WHERE thread_id IN (SELECT thread_id FROM expired)
    RETURNING thread_id
), del_blobs AS (
    DELETE FROM {SESSION_SCHEMA}.checkpoint_blobs
    WHERE thread_id IN (SELECT thread_id FROM expired)
    RETURNING thread_id
), del_checkpoints AS (
    DELETE FROM {SESSION_SCHEMA}.checkpoints
    WHERE thread_id IN (SELECT thread_id FROM expired)
    RETURNING thread_id
)
SELECT count(DISTINCT thread_id) FROM del_checkpoints;
"""


@contextmanager
def session_checkpointer(dsn: str) -> Generator[PostgresSaver, None, None]:
    """创建 PG checkpointer；DSN 需带 ``options=-csearch_path=session_state``。"""
    _verify_migration_version(dsn)
    with PostgresSaver.from_conn_string(dsn) as saver:
        yield saver


def _verify_migration_version(dsn: str) -> None:
    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute(f"SELECT max(v) FROM {SESSION_SCHEMA}.checkpoint_migrations")
        row = cur.fetchone()
    version = row[0] if row is not None else None
    if version != EXPECTED_MIGRATION_VERSION:
        raise RuntimeError(
            "会话表迁移版本不匹配："
            f"期望 {EXPECTED_MIGRATION_VERSION}，实际 {version}；"
            "请应用 db/init/07_session_state.sql 或先补齐迁移"
        )


def probe_session_store(dsn: str) -> None:
    """就绪探针：读会话表验证连接与权限，不调用模型、不执行用户 SQL。"""
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT 1 FROM {SESSION_SCHEMA}.checkpoints LIMIT 1")
            cur.fetchone()


def prune_expired_sessions(dsn: str, ttl_s: int) -> int:
    """清理过期会话，返回删除的 thread 数；``ttl_s <= 0`` 表示全部过期。"""
    with psycopg.connect(dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(_PRUNE_SQL, (ttl_s,))
            row = cur.fetchone()
    return int(row[0]) if row is not None else 0
