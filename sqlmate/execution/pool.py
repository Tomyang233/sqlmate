"""有界连接池（阶段 7.1）。

每次执行都新建连接会让 PG 连接数随并发线性增长，公网入口需要一个上界。
这里为每个 DSN 维护进程级有界连接池，同时给出三种超时：

- ``sqlmate_connect_timeout_s``：TCP 建连超时；
- ``sqlmate_pool_max_size``：单进程并发连接上限，超出排队而不是继续新建；
- ``sqlmate_pool_acquire_timeout_s``：等待可用连接的秒数，超时抛 ``PoolTimeout``，
  由调用方转成结构化错误（不重试）。

评测链路与在线入口共用同一入口，但语句超时 / 行数上限仍由调用方显式传入，
默认口径不变。多 worker / 短生命周期函数部署时可在外层再加 pgbouncer，
本项目不强制（见 ``docs/deployment.md``）。
"""

from __future__ import annotations

import atexit
import threading
from typing import Any

from psycopg import Connection
from psycopg_pool import ConnectionPool

from sqlmate.settings import get_settings

Pool = ConnectionPool[Connection[Any]]

_pools: dict[str, Pool] = {}
_lock = threading.Lock()


def _build_pool(dsn: str) -> Pool:
    settings = get_settings()
    return ConnectionPool(
        conninfo=dsn,
        # 空闲不占连接，上限与等待超时都由配置给出
        min_size=0,
        max_size=max(1, settings.sqlmate_pool_max_size),
        timeout=settings.sqlmate_pool_acquire_timeout_s,
        kwargs={
            "autocommit": True,
            "connect_timeout": settings.sqlmate_connect_timeout_s,
        },
        open=True,
        name="sqlmate",
    )


def get_pool(dsn: str) -> Pool:
    """取（必要时创建）该 DSN 的连接池；同 DSN 复用同一个池。"""
    with _lock:
        pool = _pools.get(dsn)
        if pool is None:
            pool = _build_pool(dsn)
            _pools[dsn] = pool
        return pool


def close_pools() -> None:
    """关闭并清空全部连接池；测试与进程退出时用。"""
    with _lock:
        pools = list(_pools.values())
        _pools.clear()
    for pool in pools:
        pool.close()


atexit.register(close_pools)
