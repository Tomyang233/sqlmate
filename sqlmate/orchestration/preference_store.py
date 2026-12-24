"""会话库偏好读写。调用方须提供已校验的当前客户绑定。"""

from __future__ import annotations

import psycopg

# 所有语句均限于会话库元数据，业务查询继续走执行沙箱。
_TABLE = "session_state.memory_preferences"
_BINDING = "owner_id = %s AND account = %s AND binding_version = %s"
_KEY = f"{_BINDING} AND preference_key = %s"
_INSERT = f"""
INSERT INTO {_TABLE} AS saved
    (owner_id, account, binding_version, preference_key, preference_value, confirmation_id, revision)
VALUES (%s, %s, %s, %s, %s, %s, 1)
ON CONFLICT (owner_id, account, binding_version, preference_key)
"""
_REPLACE = f"""
UPDATE {_TABLE}
SET preference_value = %s, confirmation_id = %s, revision = revision + 1
WHERE {_KEY} AND revision = %s
"""
_DELETE = f"""
{_INSERT} DO UPDATE
SET preference_value = NULL, confirmation_id = NULL, revision = saved.revision + 1
"""

# owner_id、账号和绑定版本共同隔离活动偏好与已撤销绑定的归档。
PreferenceOwner = tuple[str, str, int]


class PostgresPreferenceStore:
    def __init__(self, session_dsn: str) -> None:
        self._dsn = session_dsn

    def revision(self, owner: PreferenceOwner, key: str) -> int:
        with psycopg.connect(self._dsn) as conn, conn.cursor() as cur:
            cur.execute(f"SELECT revision FROM {_TABLE} WHERE {_KEY}", (*owner, key))
            row = cur.fetchone()
            return int(row[0]) if row is not None else 0

    def confirm(
        self, owner: PreferenceOwner, key: str, value: str, confirmation_id: str, revision: int
    ) -> bool:
        with psycopg.connect(self._dsn) as conn, conn.cursor() as cur:
            if revision == 0:
                cur.execute(f"{_INSERT} DO NOTHING", (*owner, key, value, confirmation_id))
            else:
                cur.execute(_REPLACE, (value, confirmation_id, *owner, key, revision))
            if cur.rowcount == 1:
                return True
            # 同一确认的重试可成功返回，历史确认不能覆盖后来的替换或删除。
            cur.execute(
                f"SELECT 1 FROM {_TABLE} WHERE {_KEY} AND confirmation_id = %s AND preference_value = %s",
                (*owner, key, confirmation_id, value),
            )
            return cur.fetchone() is not None

    def view(self, owner: PreferenceOwner) -> dict[str, str]:
        with psycopg.connect(self._dsn, connect_timeout=2) as conn, conn.cursor() as cur:
            # 查询流程持有会话行锁，限制偏好读取等待，包括锁表时的等待。
            cur.execute("SET LOCAL statement_timeout = '1s'")
            cur.execute(
                f"SELECT preference_key, preference_value FROM {_TABLE} "
                f"WHERE {_BINDING} AND preference_value IS NOT NULL",
                owner,
            )
            return dict(cur.fetchall())

    def delete(self, owner: PreferenceOwner, key: str) -> None:
        with psycopg.connect(self._dsn) as conn, conn.cursor() as cur:
            # 保留空值和递增版本，使删除之前产生的待确认项无法复活偏好。
            cur.execute(_DELETE, (*owner, key, None, None))
