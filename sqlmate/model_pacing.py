"""Process-local pacing shared by synchronous requests to each model gateway."""
from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from email.utils import mktime_tz, parsedate_tz
from threading import Lock

from openai import OpenAIError

PACING_ENV = "SQLMATE_MODEL_HTTP_PACING"
WINDOW_S = 60
NANOSECONDS_PER_SECOND = 1_000_000_000
DEFAULT_429_COOLDOWN_S = 10.0
_deadline: ContextVar[float | None] = ContextVar("model_request_deadline", default=None)


class GatewayPacingDeadline(OpenAIError, TimeoutError):
    """The shared gate cannot admit another request before its existing deadline."""


@contextmanager
def model_request_deadline(deadline: float):
    parent = _deadline.get()
    token = _deadline.set(deadline if parent is None else min(parent, deadline))
    try:
        yield
    finally:
        _deadline.reset(token)


def retry_after_seconds(headers: Mapping[str, str]) -> float | None:
    for name, divisor in (("retry-after-ms", 1000), ("retry-after", 1)):
        try:
            delay = float(headers.get(name, "")) / divisor
        except ValueError:
            continue
        if math.isfinite(delay):
            return delay
    try:
        date = parsedate_tz(headers.get("retry-after", ""))
        return mktime_tz(date) - time.time() if date is not None else None
    except (ValueError, OverflowError, OSError):
        return None


class GatewayPacer:
    def __init__(self, rpm: int):
        self.rpm = rpm
        self._lock = Lock()
        self._starts: deque[int] = deque()
        self._window_ns = WINDOW_S * NANOSECONDS_PER_SECOND
        self._interval_ns = (self._window_ns + rpm - 1) // rpm
        self._cooldown_until = 0.0

    def wait_for_request(self) -> tuple[int, float]:
        started = time.monotonic_ns()
        deadline = _deadline.get()
        while True:
            with self._lock:
                now = time.monotonic_ns()
                while self._starts and self._starts[0] + self._window_ns <= now:
                    self._starts.popleft()
                ready_ns = now
                if self._starts:
                    ready_ns = max(ready_ns, self._starts[-1] + self._interval_ns)
                if len(self._starts) >= self.rpm:
                    ready_ns = max(ready_ns, self._starts[0] + self._window_ns)
                ready = max(ready_ns / NANOSECONDS_PER_SECOND, self._cooldown_until)
                if deadline is not None and ready >= deadline:
                    raise GatewayPacingDeadline
                if ready_ns == now and self._cooldown_until <= now / NANOSECONDS_PER_SECOND:
                    self._starts.append(now)
                    return now, (now - started) / NANOSECONDS_PER_SECOND
                delay = max(
                    (ready_ns - now) / NANOSECONDS_PER_SECOND,
                    self._cooldown_until - now / NANOSECONDS_PER_SECOND,
                )
            time.sleep(min(delay, 60))

    def on_rate_limit(self, headers: Mapping[str, str]) -> float:
        retry_after = retry_after_seconds(headers)
        cooldown = retry_after if retry_after is not None and retry_after > 0 else DEFAULT_429_COOLDOWN_S
        with self._lock:
            now = time.monotonic_ns() / NANOSECONDS_PER_SECOND
            self._cooldown_until = max(self._cooldown_until, now + cooldown)
            return self._cooldown_until - now
