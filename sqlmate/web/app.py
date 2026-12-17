"""阶段 6.0 会话入口：只暴露 API，前端独立部署。

流程复用评测链路同一套运行内核：``run_clarification`` 负责检测、基线生成与
澄清后重生成，本模块只做三件事——把进度转成 SSE、把轮次结果按
``ClarifyResult.to_dict`` 下发、把最终结果集转成图表。

问答状态仅保存在进程内存（``SessionStore``），刷新或重启即丢；跨请求持久化
恢复归阶段 7（D16），这里不引入图编排框架，也不改动评测链路。
开发期由前端 Vite 代理访问本服务；构建后通过 ``VITE_API_BASE_URL`` 指向部署地址。
"""

from __future__ import annotations

import json
import logging
import queue
import threading
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from sqlmate.agent.clarify.detect import DetectionResult
from sqlmate.agent.clarify.loop import (
    TERM_DEGRADED,
    AnswerCallback,
    ClarifyResult,
    run_clarification,
)
from sqlmate.agent.clarify.protocol import ClarificationQuestion, build_question
from sqlmate.agent.state import AgentPhase
from sqlmate.execution.snapshot import SnapshotProbeError, probe_snapshot
from sqlmate.settings import get_settings

from .charts import ChartSpec, build_chart
from .evidence import RunNotFoundError, build_evidence, list_runs
from .explain import build_summary, trace_sql
from .session import PendingClarification, Session, SessionStore
from .security import (
    BUDGET_TTL_SECONDS,
    RATE_WINDOW_SECONDS,
    RateLimitStore,
    budget_day_key,
    build_rate_limit_store,
    client_ip,
    rate_limit_key,
)
from .stream import SSE_HEADERS, result_payload, sse_comment, sse_event

logger = logging.getLogger("sqlmate.web")

# 仅允许前端实际使用的方法与请求头，避免 "*" 放开不必要的跨域能力。
_CORS_METHODS = ["GET", "POST", "OPTIONS"]
_CORS_HEADERS = ["Content-Type"]

HEARTBEAT_S = 15.0


class _PayloadTooLarge(Exception):
    """内部信号：请求体读取超过上限。"""


class RequestSizeLimitMiddleware:
    """ASGI 中间件：限制请求体字节数，超限返回 413，不读入超大 body。"""

    def __init__(self, app: Any, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        content_length = headers.get(b"content-length")
        if content_length is not None:
            try:
                if int(content_length) > self.max_bytes:
                    await self._reject(send)
                    return
            except ValueError:
                pass
        total = 0

        async def limited_receive() -> dict[str, Any]:
            nonlocal total
            message = await receive()
            if message.get("type") == "http.request":
                total += len(message.get("body", b""))
                if total > self.max_bytes:
                    raise _PayloadTooLarge()
            return message

        try:
            await self.app(scope, limited_receive, send)
        except _PayloadTooLarge:
            await self._reject(send)

    async def _reject(self, send: Callable[[dict[str, Any]], Awaitable[None]]) -> None:
        payload = json.dumps(
            {"error": {"code": "payload_too_large", "message": "请求体过大"}}
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [(b"content-type", b"application/json; charset=utf-8")],
            }
        )
        await send({"type": "http.response.body", "body": payload})


settings = get_settings()
app = FastAPI(title="SQLMate API", version="0.1.0")
# 注册顺序：后注册的在外层先执行。CORS 与大小限制都在业务路由之外。
app.add_middleware(RequestSizeLimitMiddleware, max_bytes=settings.web_request_max_bytes)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=_CORS_METHODS,
    allow_headers=_CORS_HEADERS,
)
store = SessionStore()
# 多 worker 下用 PG 共享计数；无 state_dsn 时降级单进程内存（仅本地开发）。
rate_limit_store: RateLimitStore = build_rate_limit_store(settings)


def _check_rate(ip: str, scope: str) -> None:
    """按 (IP, scope) 固定窗口限流；超限抛 429，带 retry_after。"""
    result = rate_limit_store.check_rate(
        rate_limit_key(ip, scope),
        settings.web_rate_limit_per_minute,
        RATE_WINDOW_SECONDS,
    )
    if not result.allowed:
        raise HTTPException(
            status_code=429,
            detail={
                "code": "rate_limited",
                "message": "请求过于频繁，请稍后重试",
                "retry_after_s": result.retry_after_s,
            },
        )


def _budget_exhausted(ip: str) -> bool:
    return not rate_limit_store.check_budget(
        budget_day_key(ip), settings.web_daily_token_budget
    ).allowed


def _consume_tokens(ip: str, result: ClarifyResult) -> None:
    """累计本轮模型 token 到当日预算；失败只记日志，不阻断响应。"""
    total = sum(int((turn.tokens or {}).get("total_tokens") or 0) for turn in result.turns)
    if total <= 0:
        return
    try:
        rate_limit_store.consume_budget(budget_day_key(ip), total, BUDGET_TTL_SECONDS)
    except Exception:
        logger.exception("budget consume failed ip=%s tokens=%s", ip, total)


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """兜底：只回通用错误，不泄露堆栈、SQL 或敏感配置；详情写日志。"""
    logger.exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"error": {"code": "internal_error", "message": "服务内部错误，请稍后重试"}},
    )


class AskRequest(BaseModel):
    question: str
    session_id: str | None = None
    customer_unique_id: str | None = None


class AnswerRequest(BaseModel):
    session_id: str
    slot: str
    option_id: str


@app.get("/")
def index() -> dict[str, str]:
    """根路径只说明服务身份；页面由独立前端提供。"""
    return {"service": "sqlmate-api", "docs": "/docs", "health": "/api/health"}


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "sessions": store.count()}


@app.get("/api/meta")
def meta() -> dict[str, Any]:
    """数据集口径：演示环境是否使用裁剪快照，页面据此明示「演示裁剪 / 评测全量」。"""
    try:
        info = probe_snapshot(settings.sqlmate_dsn)
    except SnapshotProbeError:
        return {"demo_trimmed": None, "snapshot_id": None, "note": "快照信息暂不可用"}
    return {
        "demo_trimmed": info.demo,
        "snapshot_id": info.snapshot_id,
        "created_at": info.created_at,
        "note": (
            "演示裁剪数据：geolocation 去重并限制订单时间范围，评测结论基于全量快照"
            if info.demo
            else "全量快照：与评测使用同一份数据"
        ),
    }


@app.get("/api/evidence/runs")
def evidence_runs(request: Request) -> dict[str, Any]:
    """能力证据页可选的 run 列表：只含已完成、dev 全量、产物齐全的运行。"""
    _check_rate(client_ip(request, settings.web_trust_proxy), "evidence")
    return {"runs": list_runs()}


@app.get("/api/evidence")
def evidence(
    request: Request,
    run_id: str | None = None, baseline_run_id: str | None = None
) -> dict[str, Any]:
    """只读 artifacts/runs/ 的证据聚合；不调模型、不重跑沙箱。"""
    _check_rate(client_ip(request, settings.web_trust_proxy), "evidence")
    try:
        return build_evidence(run_id, baseline_run_id)
    except RunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/ask")
def ask(request: Request, payload: AskRequest) -> StreamingResponse:
    ip = client_ip(request, settings.web_trust_proxy)
    _check_rate(ip, payload.session_id or "anon")
    if _budget_exhausted(ip):
        return _sse_response(
            _error_events(payload.session_id, "budget_exhausted", "今日模型用量已达上限，请明天再试")
        )
    question = payload.question.strip()
    if not question:
        return _sse_response(_error_events(payload.session_id, "empty_question", "问题不能为空"))

    session = store.ensure(payload.session_id)
    store.remember_question(session, question, payload.customer_unique_id)
    store.set_pending(session, None)
    return _sse_response(_ask_events(session, ip))


@app.post("/api/answer")
def answer(request: Request, payload: AnswerRequest) -> StreamingResponse:
    ip = client_ip(request, settings.web_trust_proxy)
    _check_rate(ip, payload.session_id)
    if _budget_exhausted(ip):
        return _sse_response(
            _error_events(payload.session_id, "budget_exhausted", "今日模型用量已达上限，请明天再试")
        )
    session = store.get(payload.session_id)
    if session is None:
        return _sse_response(
            _error_events(payload.session_id, "session_not_found", "会话已失效，请重新提问")
        )

    pending = store.pending(session)
    if pending is None:
        return _sse_response(
            _error_events(session.session_id, "no_pending_clarification", "当前没有待确认的澄清问题")
        )
    if payload.slot != pending.slot:
        return _sse_response(
            _error_events(session.session_id, "slot_mismatch", "澄清槽位与当前问题不一致")
        )
    option_ids = {option["id"] for option in pending.options}
    if payload.option_id not in option_ids:
        return _sse_response(
            _error_events(session.session_id, "invalid_option", "选项不在澄清协议内")
        )
    return _sse_response(_answer_events(session, pending, payload.option_id, ip))


def _ask_events(session: Session, ip: str) -> Iterator[str]:
    yield sse_event(
        "session",
        {"session_id": session.session_id, "created_at": session.created_at},
    )

    def answer_callback(_: ClarificationQuestion) -> str | None:
        # 首问请求没有用户作答，始终弃权；作答只从 /api/answer 进入。
        return None

    yield from _run_events(
        session,
        session.question or "",
        session.customer_unique_id,
        detection=None,
        answer_callback=answer_callback,
        allow_clarification=True,
        ip=ip,
    )


def _answer_events(
    session: Session,
    pending: PendingClarification,
    option_id: str,
    ip: str,
) -> Iterator[str]:
    yield sse_event(
        "session",
        {"session_id": session.session_id, "created_at": session.created_at},
    )

    def answer_callback(question: ClarificationQuestion) -> str | None:
        return option_id if question.slot == pending.slot else None

    yield from _run_events(
        session,
        session.question or "",
        session.customer_unique_id,
        detection=pending.detection,
        answer_callback=answer_callback,
        allow_clarification=False,
        ip=ip,
    )


def _run_events(
    session: Session,
    question: str,
    customer_unique_id: str | None,
    *,
    detection: DetectionResult | None,
    answer_callback: AnswerCallback,
    allow_clarification: bool,
    ip: str,
) -> Iterator[str]:
    """在线程里跑运行内核，主线程按队列顺序转发阶段事件。"""
    events: queue.Queue[dict[str, Any] | None] = queue.Queue()
    outcome: dict[str, Any] = {}

    def on_phase(phase: AgentPhase) -> None:
        events.put({"event": "phase", "data": {"phase": phase.value}})

    def worker() -> None:
        try:
            outcome["result"] = run_clarification(
                question,
                answer_callback=answer_callback,
                business_semantics=True,
                customer_unique_id=customer_unique_id,
                detection=detection,
                on_phase=on_phase,
                statement_timeout_ms=settings.web_sandbox_timeout_ms,
                max_rows=settings.web_sandbox_max_rows,
            )
        except Exception:
            # 详情只写日志，不向客户端回传异常类型 / 消息 / 堆栈。
            logger.exception("clarification worker failed session=%s", session.session_id)
            outcome["error"] = True
        finally:
            events.put(None)

    thread = threading.Thread(target=worker, name="sqlmate-ask", daemon=True)
    thread.start()
    while True:
        try:
            item = events.get(timeout=HEARTBEAT_S)
        except queue.Empty:
            yield sse_comment()
            continue
        if item is None:
            break
        yield sse_event(item["event"], {"session_id": session.session_id, **item["data"]})
    thread.join()

    if outcome.get("error"):
        yield sse_event(
            "error",
            {
                "session_id": session.session_id,
                "code": "internal_error",
                "message": "服务内部错误，请稍后重试",
            },
        )
        return

    result = outcome.get("result")
    if not isinstance(result, ClarifyResult):
        yield sse_event(
            "error",
            {"session_id": session.session_id, "code": "internal_error", "message": "运行结果缺失"},
        )
        return

    _consume_tokens(ip, result)
    yield from _result_events(session, result, allow_clarification=allow_clarification)


def _result_events(
    session: Session,
    result: ClarifyResult,
    *,
    allow_clarification: bool,
) -> Iterator[str]:
    store.add_history(session, result.to_dict())
    yield sse_event("turn", {"session_id": session.session_id, "result": result.to_dict()})

    final_turn = result.turns[result.final_turn - 1] if result.turns else None
    execution = final_turn.execution if final_turn is not None else None
    if final_turn is not None and execution is not None:
        yield sse_event(
            "result",
            {"session_id": session.session_id, "turn": final_turn.turn, **result_payload(execution)},
        )
        chart = (
            build_chart(execution.columns, execution.rows)
            if execution.ok
            else ChartSpec("table", "rule", None, "execution_failed")
        )
    else:
        yield sse_event(
            "result",
            {
                "session_id": session.session_id,
                "turn": result.final_turn,
                "columns": [],
                "rows": [],
                "row_count": 0,
                "truncated": False,
                "elapsed_ms": 0.0,
                "error_code": final_turn.error_code if final_turn is not None else None,
                "error_message": None,
            },
        )
        chart = ChartSpec("table", "rule", None, "no_execution")

    summary = build_summary(
        execution.columns if execution is not None and execution.ok else (),
        execution.rows if execution is not None and execution.ok else (),
        truncated=execution.truncated if execution is not None and execution.ok else False,
        error_code=final_turn.error_code if final_turn is not None else "no_execution",
    )
    yield sse_event(
        "explain",
        {
            "session_id": session.session_id,
            "turn": result.final_turn,
            "summary": summary,
            "trace": trace_sql(final_turn.sql if final_turn is not None else "").to_dict(),
        },
    )
    yield sse_event(
        "chart",
        {
            "session_id": session.session_id,
            "turn": result.final_turn,
            **chart.to_dict(),
        },
    )

    pending = _pending_for(result) if allow_clarification else None
    if pending is not None:
        store.set_pending(session, pending)
        yield sse_event(
            "clarification",
            {"session_id": session.session_id, **pending.to_dict()},
        )
    else:
        store.set_pending(session, None)

    yield sse_event(
        "done",
        {
            "session_id": session.session_id,
            "final_turn": result.final_turn,
            "terminated_reason": result.terminated_reason,
            "needs_clarification": pending is not None,
        },
    )


def _pending_for(result: ClarifyResult) -> PendingClarification | None:
    detection = result.detection
    if (
        detection is None
        or not detection.should_clarify
        or detection.slot is None
        or result.terminated_reason != TERM_DEGRADED
    ):
        return None
    return PendingClarification.from_question(build_question(detection.slot), detection)


def _error_events(session_id: str | None, code: str, message: str) -> Iterator[str]:
    yield sse_event("error", {"session_id": session_id, "code": code, "message": message})


def _sse_response(events: Iterator[str]) -> StreamingResponse:
    return StreamingResponse(events, media_type="text/event-stream", headers=SSE_HEADERS)
