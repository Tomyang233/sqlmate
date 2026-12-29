"""Opt-in HTTP timeline for synchronous model evaluations."""
from __future__ import annotations

import json
import os
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from threading import Lock
from time import monotonic_ns, time_ns
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from uuid import uuid4

from openai import DefaultHttpxClient

from sqlmate.model_pacing import GatewayPacer, PACING_ENV

if TYPE_CHECKING:
    # openai 的 HTTP 客户端基于 httpx2 构建，事件钩子拿到的也是 httpx2 的请求/响应对象。
    import httpx2

TRACE_ENV = "SQLMATE_MODEL_HTTP_TRACE"
_case: ContextVar[tuple[str, str] | None] = ContextVar("model_http_case", default=None)
_phase: ContextVar[str | None] = ContextVar("model_http_phase", default=None)
_last: ContextVar[int | None] = ContextVar("model_http_last_request", default=None)
_client_lock = Lock()
_pacers: dict[str, GatewayPacer] = {}


@contextmanager
def model_http_case(stage: str, sample_id: str) -> Generator[None, None, None]:
    token = _case.set((stage, sample_id))
    try:
        yield
    finally:
        _case.reset(token)


@contextmanager
def model_http_phase(phase: str) -> Generator[None, None, None]:
    parent = _phase.get()
    token = _phase.set(f"{parent}.{phase}" if parent else phase)
    try:
        yield
    finally:
        _phase.reset(token)


class _Trace:
    def __init__(self, path: Path):
        self.path = path
        self.session = uuid4().hex
        self.lock = Lock()
        self.count = 0
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    def _append(
        self, event: str, sequence: int | None, *, event_ns: int | None = None, **fields: Any
    ) -> None:
        with self.path.open("a", encoding="utf-8") as output:
            output.write(json.dumps({
                "session": self.session, "request": sequence, "event": event,
                "monotonic_ns": event_ns if event_ns is not None else monotonic_ns(), **fields,
            }) + "\n")

    def start(
        self,
        request: httpx2.Request,
        *,
        admitted_ns: int | None = None,
        pacing_wait_s: float | None = None,
        pacing_rpm: int | None = None,
    ) -> int:
        current = _case.get()
        stage, sample_id = current if current is not None else (None, None)
        retry = request.headers.get("x-stainless-retry-count", "")
        with self.lock:
            self.count += 1
            self._append(
                "start", self.count, event_ns=admitted_ns, unix_ns=time_ns(), stage=stage, sample_id=sample_id,
                phase=_phase.get(), gateway=request.url.host,
                sdk_retry=int(retry) if retry.isascii() and retry.isdecimal() else None,
                pacing_wait_s=pacing_wait_s, pacing_rpm=pacing_rpm,
            )
            return self.count

    def event(self, event: str, sequence: int | None, **fields: Any) -> None:
        with self.lock:
            self._append(event, sequence, **fields)


@lru_cache(maxsize=1)
def _trace(path: str) -> _Trace:
    return _Trace(Path(path))


def _usage(response: httpx2.Response) -> dict[str, int] | None:
    if not response.is_stream_consumed or "json" not in response.headers.get("content-type", ""):
        return None
    try:
        data = response.json()
    except (ValueError, UnicodeError):
        return None
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return None
    return {
        key: usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")
        if type(usage.get(key)) is int
    } or None


class _TracingClient(DefaultHttpxClient):
    def __init__(
        self,
        trace: _Trace | None,
        timeout: float,
        *,
        pacer: GatewayPacer | None = None,
        **kwargs: Any,
    ) -> None:
        self.trace = trace
        self.pacer = pacer
        super().__init__(
            timeout=timeout, event_hooks={"request": [self._start], "response": [self._headers]},
            **kwargs,
        )

    def _start(self, request: httpx2.Request) -> None:
        admitted_ns, pacing_wait = self.pacer.wait_for_request() if self.pacer is not None else (None, None)
        if self.trace is not None:
            _last.set(self.trace.start(
                request, admitted_ns=admitted_ns, pacing_wait_s=pacing_wait,
                pacing_rpm=self.pacer.rpm if self.pacer is not None else None,
            ))

    def _headers(self, response: httpx2.Response) -> None:
        cooldown = None
        if self.pacer is not None and response.status_code == 429:
            cooldown = self.pacer.on_rate_limit(response.headers)
        if self.trace is not None:
            self.trace.event(
                "headers", _last.get(), status=response.status_code,
                retry_after=response.headers.get("retry-after"),
                retry_after_ms=response.headers.get("retry-after-ms"),
                pacing_cooldown_s=cooldown,
            )

    def send(self, request: httpx2.Request, **kwargs: Any) -> httpx2.Response:
        token = _last.set(None)
        try:
            response = super().send(request, **kwargs)
            if self.trace is not None and (sequence := _last.get()) is not None:
                self.trace.event(
                    "finish", sequence, body_complete=response.is_stream_consumed,
                    usage=_usage(response),
                )
            return response
        except Exception as exc:
            if self.trace is not None and (sequence := _last.get()) is not None:
                self.trace.event("error", sequence, error_type=type(exc).__name__)
            raise
        finally:
            _last.reset(token)


@lru_cache(maxsize=128)
def _client(path: str | None, base_url: str, timeout: float, pacer: GatewayPacer | None) -> _TracingClient:
    return _TracingClient(_trace(path) if path else None, timeout, pacer=pacer, base_url=base_url)


def model_http_client(base_url: str, timeout: float, *, rpm: int) -> dict[str, Any]:
    path = os.environ.get(TRACE_ENV)
    pacing = os.environ.get(PACING_ENV) == "1"
    if not path and not pacing:
        return {}
    with _client_lock:
        pacer = None
        if pacing and (host := urlsplit(base_url).hostname):
            if host not in _pacers:
                _pacers[host] = GatewayPacer(rpm)
            pacer = _pacers[host]
            if pacer.rpm != rpm:
                raise ValueError("LLM_HTTP_RPM must be consistent for a gateway in the same process")
        return {"http_client": _client(str(Path(path).resolve()) if path else None, base_url, timeout, pacer)}
