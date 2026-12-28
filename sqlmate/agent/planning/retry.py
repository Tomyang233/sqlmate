"""规划决策的传输重试，所有尝试和退避共用规划截止时间。"""
from __future__ import annotations

import math
import time
from collections.abc import Callable, Iterator
from functools import partial
from random import random
from typing import Any, TypeVar

from httpx import TransportError, TimeoutException
from openai import APIConnectionError, APITimeoutError, RateLimitError

from sqlmate.llm import ModelDeadlineExceeded, call_model_before
from sqlmate.model_pacing import GatewayPacingDeadline, retry_after_seconds as _retry_after

_RETRYABLE_STATUSES = {408, 409, 429}
_MAX_RETRY_AFTER_S = 120
ResponseT = TypeVar("ResponseT")


def _exception_chain(exc: BaseException) -> Iterator[BaseException]:
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def model_error_category(exc: Exception) -> str:
    """只记录脱敏类别，兼容 SDK 包装的异常。"""
    for current in _exception_chain(exc):
        status = getattr(current, "status_code", None)
        if isinstance(current, RateLimitError) or status == 429:
            return "rate_limit"
        if isinstance(current, (APITimeoutError, TimeoutException, TimeoutError)) or status in (408, 504):
            return "timeout"
    return "other"


def _retry_delay(exc: Exception, retries_taken: int) -> float | None:
    # 与当前 OpenAI SDK 的瞬时 HTTP 状态、服务端退避指令及指数退避保持一致。
    for current in _exception_chain(exc):
        status = getattr(current, "status_code", None)
        if type(status) is int:
            headers = getattr(getattr(current, "response", None), "headers", {})
            retry_after = _retry_after(headers)
            directive = headers.get("x-should-retry")
            if retry_after is not None and retry_after > _MAX_RETRY_AFTER_S:
                return None
            if directive == "false" or (directive != "true" and status not in _RETRYABLE_STATUSES and status < 500):
                return None
            if retry_after is not None and retry_after > 0:
                return retry_after
            break
        if isinstance(current, (APIConnectionError, TransportError, TimeoutError)):
            break
    else:
        return None
    return min(0.5 * 2 ** min(retries_taken, 4), 8.0) * (1 - 0.25 * random())


def invoke_with_retries(
    request: Callable[[float], ResponseT],
    *,
    deadline: float,
    timeout_s: float,
    max_retries: int,
    attempts: list[dict[str, Any]],
) -> ResponseT:
    """每次请求最多等待对照配置中的单次上限，重试以前重新检查剩余额度。"""
    if max_retries < 0 or not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ValueError("模型重试次数或超时配置无效")
    retries_taken = 0
    while True:
        now = time.monotonic()
        if now >= deadline:
            raise ModelDeadlineExceeded
        request_deadline = min(now + timeout_s, deadline)
        attempt: dict[str, Any] = {"timeout_s": round(request_deadline - now, 6)}
        attempts.append(attempt)
        try:
            response = call_model_before(request_deadline, partial(request, request_deadline))
        except Exception as exc:
            attempt.update(status="error", error_category=model_error_category(exc))
            if isinstance(exc, GatewayPacingDeadline):
                attempt["retry_stop"] = "gateway_pacing_deadline"
                raise
            if retries_taken >= max_retries or time.monotonic() >= deadline:
                raise
            delay = _retry_delay(exc, retries_taken)
            if delay is None:
                raise
            if delay >= deadline - time.monotonic():
                attempt["retry_stop"] = "insufficient_planning_budget"
                raise
            attempt["retry_delay_s"] = round(delay, 6)
            time.sleep(delay)
            retries_taken += 1
        else:
            attempt["status"] = "ok"
            return response
