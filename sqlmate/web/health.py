"""存活 / 就绪检查（阶段 7.2；阶段 7.3 增加会话状态库）。

- ``live``：只证明进程能响应，不碰任何依赖，供编排 / 隧道探针使用；
- ``ready``：检查业务库、会话（限流 / 预算）存储、会话恢复状态库与证据目录，
  业务库或存储不可用时返回 503。**不调用模型、不执行用户 SQL**，因此健康检查
  本身不产生模型费用。未配置 ``SESSION_DSN`` 时不检查会话恢复库。

探针函数独立导出，测试用 monkeypatch 替换，不需要真实数据库。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

from sqlmate.execution.pool import get_pool
from sqlmate.orchestration.checkpointer import probe_session_store
from sqlmate.settings import Settings

from .demo.demo_session_store import PostgresDemoSessions
from .security import RateLimitStore

logger = logging.getLogger("sqlmate.web")

PROBE_ACQUIRE_TIMEOUT_S = 2.0
_HEALTH_BUDGET_KEY = "health:probe"


@dataclass(frozen=True)
class ComponentHealth:
    ok: bool
    latency_ms: int
    error_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "latency_ms": self.latency_ms,
            "error_code": self.error_code,
        }


def probe_business_db(settings: Settings) -> ComponentHealth:
    """业务库只读探针：取池内连接执行 ``SELECT 1``，不查业务表。"""
    started = time.perf_counter()
    try:
        with get_pool(settings.sqlmate_dsn).connection(
            timeout=PROBE_ACQUIRE_TIMEOUT_S
        ) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
    except Exception:
        logger.warning("readiness: business db unavailable", exc_info=True)
        return ComponentHealth(False, _elapsed_ms(started), "db_unavailable")
    return ComponentHealth(True, _elapsed_ms(started))


def probe_state_store(settings: Settings, store: RateLimitStore) -> ComponentHealth:
    """会话 / 预算存储探针：读取一个探针键，不写任何计数。"""
    started = time.perf_counter()
    try:
        # 内存实现直接返回；PG 实现读 rate_counters，同时验证连接与表可读。
        store.check_budget(_HEALTH_BUDGET_KEY, 1)
    except Exception:
        logger.warning("readiness: state store unavailable", exc_info=True)
        return ComponentHealth(False, _elapsed_ms(started), "state_store_unavailable")
    return ComponentHealth(True, _elapsed_ms(started))


def probe_artifacts(settings: Settings) -> ComponentHealth:
    """证据目录探针：只读目录是否存在，不遍历产物。"""
    started = time.perf_counter()
    try:
        exists = settings.artifacts_dir.is_dir()
    except Exception:
        logger.warning("readiness: artifacts dir unavailable", exc_info=True)
        exists = False
    if not exists:
        return ComponentHealth(False, _elapsed_ms(started), "artifacts_unavailable")
    return ComponentHealth(True, _elapsed_ms(started))


def probe_session_graph(settings: Settings) -> ComponentHealth | None:
    """会话恢复库探针：读一张会话表验证连接与权限；未配置时不上报。"""
    if not settings.session_dsn:
        if settings.web_d22_enabled:
            return ComponentHealth(False, 0, "session_store_unavailable")
        return None
    started = time.perf_counter()
    try:
        if settings.web_d22_enabled:
            PostgresDemoSessions(settings.session_dsn, settings.session_ttl_s).probe()
        else:
            probe_session_store(settings.session_dsn)
    except Exception:
        logger.warning("readiness: session store unavailable", exc_info=True)
        return ComponentHealth(False, _elapsed_ms(started), "session_store_unavailable")
    return ComponentHealth(True, _elapsed_ms(started))


def probe_readiness(
    settings: Settings, store: RateLimitStore
) -> tuple[bool, dict[str, Any]]:
    """返回 ``(是否就绪, 响应体)``；业务库与状态存储是硬门槛，证据目录仅上报。"""
    components = {
        "database": probe_business_db(settings),
        "state_store": probe_state_store(settings, store),
        "artifacts": probe_artifacts(settings),
    }
    session_graph = probe_session_graph(settings)
    if session_graph is not None:
        components["session_graph"] = session_graph
    ready = (
        components["database"].ok
        and components["state_store"].ok
        and (session_graph is None or session_graph.ok)
    )
    return ready, {
        "status": "ok" if ready else "fail",
        "ok": ready,
        "components": {name: health.to_dict() for name, health in components.items()},
    }


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)
