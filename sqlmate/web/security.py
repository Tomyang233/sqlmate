"""阶段 7.0 限流与每日 token 预算：多 worker 共享计数。

存储抽象 + 两种实现：

- :class:`InMemoryRateLimitStore`：单进程内存，仅本地开发 / 单 worker 用，
  重启即丢、多 worker 限额被放大，**不满足公网验收**。
- :class:`PostgresRateLimitStore`：落 PostgreSQL ``rate_counters`` 表，
  ``INSERT ... ON CONFLICT`` 原子递增，多 worker / 重启一致（生产用）。

键空间：

- 限流固定窗口：``rl:{ip}:{session_id}:{window_id}``，window_id = 秒级时间戳 // 60
- 每日预算：``budget:{ip}:{YYYY-MM-DD}``

计数只存非敏感整数，不存问题全文、结果行或凭据。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Protocol

from fastapi import Request

from sqlmate.execution.pool import get_pool
from sqlmate.settings import Settings

RATE_WINDOW_SECONDS = 60
# 预算计数保留 3 天，便于与成本看板核对；键里已含日期，天然按天隔离。
BUDGET_TTL_SECONDS = 3 * 86400


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    remaining: int
    retry_after_s: float | None


@dataclass(frozen=True)
class BudgetResult:
    allowed: bool
    used: int
    limit: int


class RateLimitStore(Protocol):
    """限流与预算计数的统一存储契约；实现必须对并发递增原子。"""

    def check_rate(self, key: str, limit: int, window_s: int) -> RateLimitResult:
        """原子递增固定窗口计数，返回是否放行与剩余额度。"""
        ...

    def check_budget(self, day_key: str, limit: int) -> BudgetResult:
        """读取当日已用 token，返回是否仍在预算内。"""
        ...

    def consume_budget(self, day_key: str, tokens: int, ttl_s: int) -> int:
        """累加当日 token，返回累计值。"""
        ...

    def close(self) -> None:
        """释放底层资源。"""
        ...


class InMemoryRateLimitStore:
    """单进程内存实现，线程安全；重启 / 多 worker 不一致，仅本地开发用。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, tuple[int, float]] = {}  # key -> (value, expires_at_ts)

    def _sweep(self, now: float) -> None:
        expired = [k for k, (_, exp) in self._counters.items() if exp <= now]
        for k in expired:
            del self._counters[k]

    def check_rate(self, key: str, limit: int, window_s: int) -> RateLimitResult:
        now = time.time()
        with self._lock:
            self._sweep(now)
            value, exp = self._counters.get(key, (0, now + window_s))
            value += 1
            self._counters[key] = (value, exp)
            return RateLimitResult(
                allowed=value <= limit,
                remaining=max(0, limit - value),
                retry_after_s=max(0.0, exp - now) if value > limit else None,
            )

    def check_budget(self, day_key: str, limit: int) -> BudgetResult:
        now = time.time()
        with self._lock:
            self._sweep(now)
            value, _ = self._counters.get(day_key, (0, now))
            return BudgetResult(allowed=value < limit, used=value, limit=limit)

    def consume_budget(self, day_key: str, tokens: int, ttl_s: int) -> int:
        now = time.time()
        with self._lock:
            self._sweep(now)
            value, _ = self._counters.get(day_key, (0, now + ttl_s))
            value += tokens
            self._counters[day_key] = (value, now + ttl_s)
            return value

    def close(self) -> None:
        return None


class PostgresRateLimitStore:
    """PostgreSQL 实现：单表原子计数，多 worker / 重启一致。

    连接走有界池（``sqlmate.execution.pool``），避免计数查询把 PG 连接数打满。
    """

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def check_rate(self, key: str, limit: int, window_s: int) -> RateLimitResult:
        now_ts = time.time()
        expires_at = datetime.fromtimestamp(now_ts + window_s, tz=timezone.utc)
        with get_pool(self._dsn).connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO rate_counters (key, value, expires_at) "
                    "VALUES (%s, 1, %s) "
                    "ON CONFLICT (key) DO UPDATE SET value = rate_counters.value + 1 "
                    "RETURNING value",
                    (key, expires_at),
                )
                row = cur.fetchone()
        value = int(row[0]) if row is not None else 1
        return RateLimitResult(
            allowed=value <= limit,
            remaining=max(0, limit - value),
            retry_after_s=max(0.0, window_s - (now_ts % window_s)) if value > limit else None,
        )

    def check_budget(self, day_key: str, limit: int) -> BudgetResult:
        with get_pool(self._dsn).connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT value FROM rate_counters WHERE key = %s", (day_key,))
                row = cur.fetchone()
        used = int(row[0]) if row is not None else 0
        return BudgetResult(allowed=used < limit, used=used, limit=limit)

    def consume_budget(self, day_key: str, tokens: int, ttl_s: int) -> int:
        expires_at = datetime.fromtimestamp(time.time() + ttl_s, tz=timezone.utc)
        with get_pool(self._dsn).connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO rate_counters (key, value, expires_at) "
                    "VALUES (%s, %s, %s) "
                    "ON CONFLICT (key) DO UPDATE "
                    "SET value = rate_counters.value + EXCLUDED.value "
                    "RETURNING value",
                    (day_key, tokens, expires_at),
                )
                row = cur.fetchone()
        return int(row[0]) if row is not None else tokens

    def close(self) -> None:
        return None


def build_rate_limit_store(settings: Settings) -> RateLimitStore:
    """按配置选择存储后端；auto 在有 state_dsn 时用 PG，否则降级内存。"""
    backend = settings.web_rate_limit_backend
    if backend == "memory":
        return InMemoryRateLimitStore()
    if backend == "postgres":
        if not settings.web_state_dsn:
            raise ValueError("WEB_RATE_LIMIT_BACKEND=postgres 需要配置 WEB_STATE_DSN")
        return PostgresRateLimitStore(settings.web_state_dsn)
    if settings.web_state_dsn:
        return PostgresRateLimitStore(settings.web_state_dsn)
    return InMemoryRateLimitStore()


def client_ip(request: Request, trust_proxy: bool) -> str:
    """取客户端 IP：反代后信任 X-Forwarded-For 最左值，否则用直连地址。"""
    if trust_proxy:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
    client = request.client
    return client.host if client is not None else "unknown"


def rate_limit_key(ip: str, session_id: str) -> str:
    window_id = int(time.time()) // RATE_WINDOW_SECONDS
    return f"rl:{ip}:{session_id}:{window_id}"


def budget_day_key(ip: str, today: date | None = None) -> str:
    today = today or datetime.now().date()
    return f"budget:{ip}:{today.isoformat()}"
