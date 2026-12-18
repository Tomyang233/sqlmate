"""请求级可观测上下文（阶段 7.2）。

一次 HTTP 请求创建一个 :class:`RequestContext`，由中间件绑定到 contextvar。
contextvar 的拷贝共享同一个对象引用，因此同步路由（线程池）与 SSE 生成器都能往
同一份上下文里补 ``session_id``、澄清轮次与 token 用量，中间件在请求结束时统一
写一条指标。这里只保存标识与计数，不保存问题全文、SQL 或结果行。
"""

from __future__ import annotations

import contextvars
import re
import uuid
from dataclasses import dataclass, field

REQUEST_ID_HEADER = "x-request-id"
MAX_REQUEST_ID_LENGTH = 64
_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


@dataclass
class LlmUsage:
    """一次模型调用的用量；模型名由角色解析，价格在落盘时按配置估算。"""

    role: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    error_code: str | None = None


@dataclass
class RequestContext:
    """单次请求的可观测字段；由中间件创建，业务代码按需补充。"""

    request_id: str
    method: str = ""
    route: str = ""
    session_id: str | None = None
    rate_limited: bool = False
    budget_blocked: bool = False
    error_code: str | None = None
    clarify_turns: int = 0
    repair_turns: int = 0
    usages: list[LlmUsage] = field(default_factory=list)


_current: contextvars.ContextVar[RequestContext | None] = contextvars.ContextVar(
    "sqlmate_request_context", default=None
)


def new_request_id() -> str:
    """生成新的 request_id：32 位十六进制，足够日志检索且不含敏感信息。"""
    return uuid.uuid4().hex


def normalize_request_id(raw: str | None) -> str | None:
    """校验客户端传入的 request_id；不合法时返回 None（由中间件重新生成）。"""
    if not raw:
        return None
    candidate = raw.strip()
    if not _REQUEST_ID_PATTERN.match(candidate):
        return None
    return candidate


def bind_context(context: RequestContext) -> contextvars.Token[RequestContext | None]:
    return _current.set(context)


def reset_context(token: contextvars.Token[RequestContext | None]) -> None:
    _current.reset(token)


def current_context() -> RequestContext | None:
    return _current.get()


def current_request_id() -> str | None:
    context = _current.get()
    return context.request_id if context is not None else None


def set_session_id(session_id: str | None) -> None:
    """补会话标识；只接受短 id，避免把任意客户端字符串写进日志与指标。"""
    context = _current.get()
    if context is None or not session_id:
        return
    if len(session_id) > MAX_REQUEST_ID_LENGTH:
        return
    context.session_id = session_id


def note_budget_blocked() -> None:
    context = _current.get()
    if context is not None:
        context.budget_blocked = True


def note_error_code(error_code: str | None) -> None:
    context = _current.get()
    if context is not None and error_code:
        context.error_code = error_code


def note_clarify_turns(turns: int, repair_turns: int = 0) -> None:
    context = _current.get()
    if context is None:
        return
    context.clarify_turns = max(0, turns)
    context.repair_turns = max(0, repair_turns)


def record_llm_usage(
    *,
    role: str,
    model: str,
    tokens: dict[str, int] | None,
    error_code: str | None = None,
) -> None:
    """记录一次模型调用；tokens 为空或全零时不落行，避免噪声。"""
    context = _current.get()
    if context is None or not tokens:
        return
    input_tokens = int(tokens.get("input_tokens") or 0)
    output_tokens = int(tokens.get("output_tokens") or 0)
    total_tokens = int(tokens.get("total_tokens") or (input_tokens + output_tokens))
    if input_tokens <= 0 and output_tokens <= 0 and total_tokens <= 0:
        return
    context.usages.append(
        LlmUsage(
            role=role,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            error_code=error_code,
        )
    )
