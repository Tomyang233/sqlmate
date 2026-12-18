"""请求级运行指标落盘（阶段 7.2）。

每个请求一行 ``web_request_metrics``，每次模型调用一行 ``web_llm_usage``，
两者用 ``request_id`` 关联。写入走 state 库（``WEB_STATE_DSN``）的有界连接池，
失败只记日志、不影响响应；没有 state 库时退化为 :class:`NullMetricsRecorder`，
不落盘、不假装有看板。

落盘内容只有标识、计数与估算成本：不存问题全文、SQL、结果行或凭据。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Protocol

from sqlmate.execution.pool import get_pool
from sqlmate.settings import Settings

from .context import LlmUsage, RequestContext

logger = logging.getLogger("sqlmate.metrics")


class MetricsRecorder(Protocol):
    """指标写入契约；实现不得抛异常影响响应（调用方仍会兜底）。"""

    async def record(
        self, context: RequestContext, *, status: int, latency_ms: int
    ) -> None: ...


class NullMetricsRecorder:
    """未配置 state 库或关闭指标时的空实现。"""

    async def record(
        self, context: RequestContext, *, status: int, latency_ms: int
    ) -> None:
        return None


class PostgresMetricsRecorder:
    """写 PostgreSQL 的 ``web_request_metrics`` / ``web_llm_usage``。"""

    def __init__(self, dsn: str, settings: Settings) -> None:
        self._dsn = dsn
        self._env = settings.sqlmate_env
        self._release = settings.sqlmate_release
        self._price_input = settings.llm_price_input_per_1m
        self._price_output = settings.llm_price_output_per_1m

    async def record(
        self, context: RequestContext, *, status: int, latency_ms: int
    ) -> None:
        await asyncio.to_thread(self._insert, context, status, latency_ms)

    def _insert(self, context: RequestContext, status: int, latency_ms: int) -> None:
        with get_pool(self._dsn).connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO web_request_metrics "
                    "(request_id, session_id, route, method, status, latency_ms, "
                    " rate_limited, budget_blocked, error_code, clarify_turns, "
                    " repair_turns, env, release) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        context.request_id,
                        context.session_id,
                        context.route,
                        context.method,
                        status,
                        latency_ms,
                        context.rate_limited,
                        context.budget_blocked,
                        context.error_code,
                        context.clarify_turns,
                        context.repair_turns,
                        self._env,
                        self._release,
                    ),
                )
                for usage in context.usages:
                    cur.execute(
                        "INSERT INTO web_llm_usage "
                        "(request_id, session_id, role, model, input_tokens, "
                        " output_tokens, total_tokens, est_cost, error_code, env, release) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                        (
                            context.request_id,
                            context.session_id,
                            usage.role,
                            usage.model,
                            usage.input_tokens,
                            usage.output_tokens,
                            usage.total_tokens,
                            self._cost(usage),
                            usage.error_code,
                            self._env,
                            self._release,
                        ),
                    )

    def _cost(self, usage: LlmUsage) -> float:
        return round(
            usage.input_tokens / 1_000_000 * self._price_input
            + usage.output_tokens / 1_000_000 * self._price_output,
            6,
        )


def build_metrics_recorder(settings: Settings) -> MetricsRecorder:
    """按配置选择 recorder；无 state 库时只保留日志，不落盘。"""
    if not settings.web_metrics_enabled:
        return NullMetricsRecorder()
    if not settings.web_state_dsn:
        logger.info("metrics disabled: WEB_STATE_DSN 未配置，指标只写日志")
        return NullMetricsRecorder()
    return PostgresMetricsRecorder(settings.web_state_dsn, settings)
