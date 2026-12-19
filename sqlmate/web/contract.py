"""在线 API 契约常量：SSE 事件名与结构化错误码。

事件名同时出现在 SSE 帧与 ``docs/architecture/api-contract.md`` 的事件表，
错误码同时出现在 SSE ``error`` 事件、HTTP 错误响应与同一份契约文档的错误码表。
集中在此处，避免字面量散落在路由与图入口；``tests/unit/test_web_contract.py``
校验文档表格与这里保持一致。
"""

from __future__ import annotations

SSE_SESSION = "session"
SSE_PHASE = "phase"
SSE_CLARIFICATION = "clarification"
SSE_TURN = "turn"
SSE_RESULT = "result"
SSE_EXPLAIN = "explain"
SSE_CHART = "chart"
SSE_DONE = "done"
SSE_ERROR = "error"

SSE_EVENTS: tuple[str, ...] = (
    SSE_SESSION,
    SSE_PHASE,
    SSE_CLARIFICATION,
    SSE_TURN,
    SSE_RESULT,
    SSE_EXPLAIN,
    SSE_CHART,
    SSE_DONE,
    SSE_ERROR,
)

ERR_PAYLOAD_TOO_LARGE = "payload_too_large"
ERR_EMPTY_QUESTION = "empty_question"
ERR_BUDGET_EXHAUSTED = "budget_exhausted"
ERR_RATE_LIMITED = "rate_limited"
ERR_SESSION_NOT_FOUND = "session_not_found"
ERR_NO_PENDING_CLARIFICATION = "no_pending_clarification"
ERR_SLOT_MISMATCH = "slot_mismatch"
ERR_INVALID_OPTION = "invalid_option"
ERR_SESSION_GRAPH = "session_graph_error"
ERR_INTERNAL = "internal_error"
ERR_METRICS_UNAUTHORIZED = "metrics_unauthorized"
ERR_METRICS_UNAVAILABLE = "metrics_unavailable"
ERR_INVALID_WINDOW = "invalid_window"

ERROR_CODES: tuple[str, ...] = (
    ERR_PAYLOAD_TOO_LARGE,
    ERR_EMPTY_QUESTION,
    ERR_BUDGET_EXHAUSTED,
    ERR_RATE_LIMITED,
    ERR_SESSION_NOT_FOUND,
    ERR_NO_PENDING_CLARIFICATION,
    ERR_SLOT_MISMATCH,
    ERR_INVALID_OPTION,
    ERR_SESSION_GRAPH,
    ERR_INTERNAL,
    ERR_METRICS_UNAUTHORIZED,
    ERR_METRICS_UNAVAILABLE,
    ERR_INVALID_WINDOW,
)

__all__ = [
    "ERROR_CODES",
    "ERR_BUDGET_EXHAUSTED",
    "ERR_EMPTY_QUESTION",
    "ERR_INTERNAL",
    "ERR_INVALID_OPTION",
    "ERR_INVALID_WINDOW",
    "ERR_METRICS_UNAUTHORIZED",
    "ERR_METRICS_UNAVAILABLE",
    "ERR_NO_PENDING_CLARIFICATION",
    "ERR_PAYLOAD_TOO_LARGE",
    "ERR_RATE_LIMITED",
    "ERR_SESSION_GRAPH",
    "ERR_SESSION_NOT_FOUND",
    "ERR_SLOT_MISMATCH",
    "SSE_CHART",
    "SSE_CLARIFICATION",
    "SSE_DONE",
    "SSE_ERROR",
    "SSE_EVENTS",
    "SSE_EXPLAIN",
    "SSE_PHASE",
    "SSE_RESULT",
    "SSE_SESSION",
    "SSE_TURN",
]
