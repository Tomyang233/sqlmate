"""SSE 帧编码与结果集序列化。

所有事件统一以 ``session_id`` 作为第一个字段，前端据此把事件归入对应会话。
结果集里的 Decimal / datetime 在这里转成 JSON 可序列化值，避免页面因
序列化失败而中断。
"""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Mapping

from sqlmate.execution.sandbox import SandboxResult

SSE_HEADERS: dict[str, str] = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def sse_event(event: str, data: Mapping[str, Any]) -> str:
    payload = json.dumps(dict(data), ensure_ascii=False, default=_json_default)
    return f"event: {event}\ndata: {payload}\n\n"


def sse_comment(text: str = "keep-alive") -> str:
    """心跳注释帧：保持连接存活，不触发前端事件。"""
    return f": {text}\n\n"


def jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        if value.hour or value.minute or value.second or value.microsecond:
            return value.isoformat(sep=" ")
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def result_payload(execution: SandboxResult) -> dict[str, Any]:
    return {
        "columns": list(execution.columns),
        "rows": [[jsonable(value) for value in row] for row in execution.rows],
        "row_count": execution.row_count,
        "truncated": execution.truncated,
        "elapsed_ms": round(execution.elapsed_ms, 1),
        "error_code": execution.error_code,
        "error_message": execution.error_message,
    }


def _json_default(value: Any) -> Any:
    return jsonable(value)


__all__ = ["SSE_HEADERS", "jsonable", "result_payload", "sse_comment", "sse_event"]
