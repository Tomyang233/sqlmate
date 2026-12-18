"""结构化日志与脱敏（阶段 7.2）。

- JSON formatter：一行一条，字段固定，便于采集与按 ``request_id`` 检索；
- 上下文过滤器：从 contextvar 取 ``request_id`` / ``session_id`` 注入每条日志；
- :func:`scrub`：统一清除密钥类字段与 DSN 密码，日志与 Sentry 共用同一套规则。

默认不记录问题全文、SQL 或结果行：这些内容本就不进日志参数，异常消息里的
密钥由 ``scrub`` 兜底。
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, timezone
from typing import Any, TextIO

from sqlmate.settings import Settings

from .context import current_context

_LOG_HANDLER_NAME = "sqlmate-observability"

# key=value / key: value 形式的密钥字段（不强行要求词边界，兼容 LLM_API_KEY 这类前缀）
_SECRET_PAIR = re.compile(
    r"(api[_-]?key|password|passwd|secret|access[_-]?token|authorization)"
    r"(\s*[=:]\s*)(\S+)",
    re.IGNORECASE,
)
# DSN 里的密码段：postgresql://user:password@host
_DSN_PASSWORD = re.compile(r"((?:postgresql|postgres)(?:\+\w+)?://[^:\s/]+:)([^@\s]+)(@)")
_BEARER = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-]{8,}")

_EXTRA_FIELDS = (
    "event",
    "status",
    "latency_ms",
    "error_code",
    "method",
    "route",
    "clarify_turns",
    "repair_turns",
)

_configured = False


def scrub(text: str) -> str:
    """清除密钥、DSN 密码与 Bearer token；用于日志与 Sentry 上报前。"""
    cleaned = _BEARER.sub(r"\1 ***", text)
    cleaned = _SECRET_PAIR.sub(r"\1\2***", cleaned)
    return _DSN_PASSWORD.sub(r"\1***\3", cleaned)


class ContextFilter(logging.Filter):
    """把当前请求上下文补到日志记录上；没有请求上下文时填 ``-``。"""

    def filter(self, record: logging.LogRecord) -> bool:
        context = current_context()
        record.request_id = context.request_id if context is not None else "-"
        record.session_id = (context.session_id if context is not None else None) or "-"
        record.route = (context.route if context is not None else None) or "-"
        return True


class JsonFormatter(logging.Formatter):
    """一行一个 JSON 对象；异常只带类型、消息与脱敏后的 traceback。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "message": scrub(record.getMessage()),
            "request_id": getattr(record, "request_id", "-"),
            "session_id": getattr(record, "session_id", "-"),
        }
        route = getattr(record, "route", None)
        if route and route != "-":
            payload["route"] = route
        for field_name in _EXTRA_FIELDS:
            value = getattr(record, field_name, None)
            if value is not None:
                payload[field_name] = value
        if record.exc_info and record.exc_info[0] is not None:
            payload["exc_type"] = record.exc_info[0].__name__
            payload["traceback"] = scrub(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    """本地人读格式，字段与 JSON 保持一致。"""

    def __init__(self) -> None:
        super().__init__(
            "%(asctime)s %(levelname)s %(name)s request_id=%(request_id)s"
            " session_id=%(session_id)s %(message)s"
        )
        self._json = JsonFormatter()

    def formatException(self, ei: Any) -> str:  # noqa: N802 - 覆盖基类签名
        return scrub(self._json.formatException(ei))


def build_formatter(log_format: str) -> logging.Formatter:
    return JsonFormatter() if log_format == "json" else TextFormatter()


def build_handler(
    settings: Settings, stream: TextIO | None = None
) -> logging.StreamHandler[TextIO]:
    """构造带上下文与脱敏的 handler；测试可传入内存流捕获输出。"""
    handler: logging.StreamHandler[TextIO] = logging.StreamHandler(stream or sys.stderr)
    handler.set_name(_LOG_HANDLER_NAME)
    handler.setFormatter(build_formatter(settings.log_format))
    handler.addFilter(ContextFilter())
    return handler


def configure_logging(settings: Settings, *, force: bool = False) -> logging.Handler:
    """给根 logger 装结构化 handler；重复调用不叠加。"""
    global _configured
    root = logging.getLogger()
    existing = [item for item in root.handlers if item.get_name() == _LOG_HANDLER_NAME]
    if _configured and not force and existing:
        return existing[0]
    for item in existing:
        root.removeHandler(item)
    handler = build_handler(settings)
    root.addHandler(handler)
    root.setLevel(_level(settings.log_level))
    _configured = True
    return handler


def _level(name: str) -> int:
    value = getattr(logging, name.upper(), None)
    return value if isinstance(value, int) else logging.INFO
