"""请求可观测中间件（阶段 7.2）。

负责三件事：

1. 生成 / 透传 ``request_id`` 并回写响应头，绑定请求上下文；
2. 请求结束时输出一条结构化 ``http_request`` 日志（路由、状态码、延迟、错误码）；
3. 把请求级指标交给 recorder 落盘（无 state 库时退化为不落盘）。

中间件放在最外层，SSE 的延迟按整个响应结束计算；健康检查探针降为 debug，
避免每 15 秒一次的心跳刷日志。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from .context import (
    REQUEST_ID_HEADER,
    RequestContext,
    bind_context,
    new_request_id,
    normalize_request_id,
    reset_context,
)
from .metrics import MetricsRecorder
from .sentry import tag_request_id

logger = logging.getLogger("sqlmate.web")

_QUIET_PREFIXES = ("/api/health",)


class ObservabilityMiddleware:
    """纯 ASGI 中间件；不读取请求体，兼容 SSE 流式响应。"""

    def __init__(self, app: Any, recorder: MetricsRecorder | None = None) -> None:
        self.app = app
        self.recorder = recorder

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        raw_request_id = headers.get(REQUEST_ID_HEADER.encode("latin-1"))
        request_id = normalize_request_id(
            raw_request_id.decode("latin-1") if raw_request_id else None
        ) or new_request_id()
        route = str(scope.get("path") or "")
        context = RequestContext(
            request_id=request_id,
            method=str(scope.get("method") or ""),
            route=route,
        )
        token = bind_context(context)
        tag_request_id(request_id)
        state: dict[str, int] = {"status": 500}
        started = time.perf_counter()

        async def send_with_request_id(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                state["status"] = int(message.get("status", 500))
                current = list(message.get("headers") or [])
                current = [
                    (key, value)
                    for key, value in current
                    if key.lower() != REQUEST_ID_HEADER.encode("latin-1")
                ]
                current.append(
                    (REQUEST_ID_HEADER.encode("latin-1"), request_id.encode("latin-1"))
                )
                message["headers"] = current
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            latency_ms = int((time.perf_counter() - started) * 1000)
            status = state["status"]
            context.rate_limited = context.rate_limited or status == 429
            log = logger.debug if route.startswith(_QUIET_PREFIXES) else logger.info
            log(
                "http_request",
                extra={
                    "event": "http_request",
                    "status": status,
                    "latency_ms": latency_ms,
                    "method": context.method,
                    "error_code": context.error_code,
                    "clarify_turns": context.clarify_turns,
                    "repair_turns": context.repair_turns,
                },
            )
            reset_context(token)
            if self.recorder is not None:
                try:
                    await self.recorder.record(context, status=status, latency_ms=latency_ms)
                except Exception:
                    logger.exception("metrics record failed")
