"""阶段 7.2 可观测性：请求上下文、结构化日志、Sentry 与运行指标。

与 web / agent / execution 都相关的横切能力集中在本包；评测链路不导入本包，
``runner`` 仍保持自研轻量（D16）。
"""

from __future__ import annotations

from .context import (
    REQUEST_ID_HEADER,
    LlmUsage,
    RequestContext,
    current_context,
    current_request_id,
    new_request_id,
    normalize_request_id,
    note_budget_blocked,
    note_clarify_turns,
    note_error_code,
    record_llm_usage,
    set_session_id,
)
from .logging import configure_logging, scrub
from .middleware import ObservabilityMiddleware
from .metrics import MetricsRecorder, NullMetricsRecorder, build_metrics_recorder
from .sentry import init_sentry, scrub_event

__all__ = [
    "REQUEST_ID_HEADER",
    "LlmUsage",
    "MetricsRecorder",
    "NullMetricsRecorder",
    "ObservabilityMiddleware",
    "RequestContext",
    "build_metrics_recorder",
    "configure_logging",
    "current_context",
    "current_request_id",
    "init_sentry",
    "new_request_id",
    "normalize_request_id",
    "note_budget_blocked",
    "note_clarify_turns",
    "note_error_code",
    "record_llm_usage",
    "scrub",
    "scrub_event",
    "set_session_id",
]
