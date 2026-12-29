"""阶段 6.0 会话入口：只暴露 API，前端独立部署。

流程复用评测链路同一套运行内核：``run_clarification`` 负责检测、基线生成与
澄清后重生成，本模块只做三件事——把进度转成 SSE、把轮次结果按
``ClarifyResult.to_dict`` 下发、把最终结果集转成图表。

阶段 7.3：配置 ``SESSION_DSN`` 时在线入口改走 ``session_graph``（LangGraph +
PG checkpointer），``session_id`` 映射 ``thread_id``，澄清追问用
``interrupt()`` / ``Command(resume=option_id)`` 承接；未配置时沿用进程内
``SessionStore``，两条路径共享同一套 SSE 契约。
开发期由前端 Vite 代理访问本服务；构建后通过 ``VITE_API_BASE_URL`` 指向部署地址。

阶段 7.2：最外层加可观测中间件（request_id / 结构化日志 / 指标落盘），
提供 ``/api/health/live``、``/api/health/ready`` 与只读的 ``/api/metrics/summary``。
"""

from __future__ import annotations

import json
import logging
import queue
import secrets
import threading
import time
import uuid
from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Generator,
    Iterator,
)
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from sqlmate.agent.clarify.detect import DetectionResult
from sqlmate.agent.clarify.knowledge import ground_options
from sqlmate.agent.knowledge_context import KnowledgeLookup
from sqlmate.agent.clarify.loop import (
    TERM_DEGRADED,
    AnswerCallback,
    ClarifyResult,
    FirstTurn,
    continue_after_choice,
    run_clarification,
    run_first_turn,
)
from sqlmate.agent.clarify.protocol import ClarificationQuestion, build_question
from sqlmate.agent.state import AgentPhase, AgentState
from sqlmate.agent.planning.loop import PlanningLimits
from sqlmate.execution.snapshot import SnapshotProbeError, probe_snapshot
from sqlmate.observability import (
    ObservabilityMiddleware,
    build_metrics_recorder,
    configure_logging,
    init_sentry,
    note_budget_blocked,
    note_clarify_turns,
    note_error_code,
    record_llm_usage,
    set_session_id,
)
from sqlmate.observability.summary import (
    MetricsUnavailableError,
    build_summary as build_metrics_summary,
)
from sqlmate.settings import get_settings

from .presentation.charts import ChartSpec, build_chart
from .contract import (
    ERR_BUDGET_EXHAUSTED,
    ERR_EMPTY_QUESTION,
    ERR_INTERNAL,
    ERR_INVALID_OPTION,
    ERR_INVALID_WINDOW,
    ERR_METRICS_UNAUTHORIZED,
    ERR_METRICS_UNAVAILABLE,
    ERR_NO_PENDING_CLARIFICATION,
    ERR_PAYLOAD_TOO_LARGE,
    ERR_RATE_LIMITED,
    ERR_SESSION_NOT_FOUND,
    ERR_SLOT_MISMATCH,
    SSE_CHART,
    SSE_CLARIFICATION,
    SSE_DONE,
    SSE_ERROR,
    SSE_EXPLAIN,
    SSE_PHASE,
    SSE_RESULT,
    SSE_SESSION,
    SSE_TURN,
)
from .demo.demo_access import DemoAccess, DemoOutcome
from .evidence import RunNotFoundError, build_evidence, list_runs
from .presentation.explain import build_summary, trace_sql
from .health import probe_readiness
from .sessions.session import PendingClarification, Session, SessionStore, valid_session_id
from .sessions.session_graph import (
    GraphOutcome,
    SessionGraphError,
    SessionNotFound,
    graph_enabled,
    prune_sessions_if_due,
    resume_question,
    run_question,
)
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
_CORS_HEADERS = ["Content-Type", "Authorization"]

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
            {"error": {"code": ERR_PAYLOAD_TOO_LARGE, "message": "请求体过大"}}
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
configure_logging(settings)
init_sentry(settings)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    """启动时清理过期会话；失败只记日志，不阻断启动。"""
    if settings.web_d22_enabled:
        DemoAccess(settings)
    if graph_enabled(settings):
        prune_sessions_if_due(settings, now=time.monotonic())
    yield


app = FastAPI(title="SQLMate API", version="0.1.0", lifespan=lifespan)
# 注册顺序：后注册的在外层先执行。可观测中间件在最外层，覆盖 413 / 429 等提前响应。
app.add_middleware(RequestSizeLimitMiddleware, max_bytes=settings.web_request_max_bytes)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=_CORS_METHODS,
    allow_headers=_CORS_HEADERS,
    # 前端需要读取回写的 request_id，才可能把页面错误与后端日志关联。
    expose_headers=["X-Request-ID"],
)
store = SessionStore()
# 多 worker 下用 PG 共享计数；无 state_dsn 时降级单进程内存（仅本地开发）。
rate_limit_store: RateLimitStore = build_rate_limit_store(settings)
# 指标写入同一 state 库；未配置时退化为不落盘（只保留结构化日志）。
metrics_recorder = build_metrics_recorder(settings)
app.add_middleware(ObservabilityMiddleware, recorder=metrics_recorder)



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
                "code": ERR_RATE_LIMITED,
                "message": "请求过于频繁，请稍后重试",
                "retry_after_s": result.retry_after_s,
            },
        )


def _budget_exhausted(ip: str) -> bool:
    return not rate_limit_store.check_budget(
        budget_day_key(ip), settings.web_daily_token_budget
    ).allowed


def _consume_tokens(ip: str, total: int) -> None:
    """累计 token 到当日预算；失败只记日志，不阻断响应。"""
    if total <= 0:
        return
    try:
        rate_limit_store.consume_budget(budget_day_key(ip), total, BUDGET_TTL_SECONDS)
    except Exception:
        logger.exception("budget consume failed ip=%s tokens=%s", ip, total)


def _result_tokens(result: ClarifyResult) -> int:
    return sum(int((turn.tokens or {}).get("total_tokens") or 0) for turn in result.turns)


def _first_tokens(first: FirstTurn) -> int:
    """首问在中断处挂起时的成本：检测 + 首轮生成。"""
    total = int((first.turn.tokens or {}).get("total_tokens") or 0)
    if first.detection is not None:
        total += int((first.detection.tokens or {}).get("total_tokens") or 0)
    return total


def _model_name(role: str) -> str:
    """指标里的模型名；未配置模型时标记 unconfigured，不阻断响应。"""
    try:
        if role == "fast":
            return settings.model_for("fast")
        return settings.model_for("sql")
    except ValueError:
        return "unconfigured"


def _record_result_metrics(
    result: ClarifyResult, *, count_detection: bool, skip_first: bool = False,
) -> None:
    """把澄清轮次、错误码与分角色 token 记到请求上下文，由中间件统一落盘。

    ``count_detection`` 只在检测发生的那次请求为 True（内存实现的首问、图实现的
    非中断首问），续跑请求复用既有检测结论，不重复计数。
    """
    note_clarify_turns(len(result.turns))
    final_turn = result.turns[result.final_turn - 1] if result.turns else None
    if final_turn is not None:
        note_error_code(final_turn.error_code)
    charged_turns = result.turns[1:] if skip_first else result.turns
    for turn in charged_turns:
        record_llm_usage(
            role="sql",
            model=_model_name("sql"),
            tokens=turn.tokens,
            error_code=turn.error_code,
        )
    if count_detection and result.detection is not None:
        record_llm_usage(
            role="fast",
            model=_model_name("fast"),
            tokens=result.detection.tokens,
        )


def _record_first_metrics(first: FirstTurn) -> None:
    """首问在澄清中断处挂起时，只统计已发生的检测与首轮生成成本。"""
    note_clarify_turns(1)
    record_llm_usage(
        role="sql",
        model=_model_name("sql"),
        tokens=first.turn.tokens,
        error_code=first.turn.error_code,
    )
    if first.detection is not None:
        record_llm_usage(
            role="fast",
            model=_model_name("fast"),
            tokens=first.detection.tokens,
        )


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """兜底：只回通用错误，不泄露堆栈、SQL 或敏感配置；详情写日志。"""
    logger.exception("unhandled error on %s %s", request.method, request.url.path)
    note_error_code(ERR_INTERNAL)
    return JSONResponse(
        status_code=500,
        content={"error": {"code": ERR_INTERNAL, "message": "服务内部错误，请稍后重试"}},
    )


class AskRequest(BaseModel):
    question: str
    session_id: str | None = None
    customer_unique_id: str | None = None


class AnswerRequest(BaseModel):
    session_id: str
    slot: str
    option_id: str
    interaction_id: str | None = None


class PreferenceProposal(BaseModel):
    session_id: str
    interaction_id: str
    key: str
    value: str


class PreferenceConfirmation(BaseModel):
    session_id: str
    confirmation_id: str


class PreferenceDeletion(BaseModel):
    key: str


@app.get("/")
def index() -> dict[str, str]:
    """根路径只说明服务身份；页面由独立前端提供。"""
    return {"service": "sqlmate-api", "docs": "/docs", "health": "/api/health"}


@app.get("/api/health")
def health() -> dict[str, Any]:
    """进程存活信息；``sessions`` 仅内存实现有意义，图实现返回 None。"""
    if graph_enabled(settings):
        return {"ok": True, "sessions": None, "session_backend": "graph"}
    return {"ok": True, "sessions": store.count(), "session_backend": "memory"}


@app.get("/api/health/live")
def health_live() -> dict[str, Any]:
    """存活探针：只证明进程能响应，不碰数据库、模型或沙箱。"""
    return {"ok": True, "status": "live"}


@app.get("/api/health/ready")
def health_ready() -> JSONResponse:
    """就绪探针：业务库 + 会话存储；失败返回 503，成功不调用 LLM。"""
    ready, payload = probe_readiness(settings, rate_limit_store)
    return JSONResponse(status_code=200 if ready else 503, content=payload)


@app.get("/api/metrics/summary")
def metrics_summary(
    request: Request, days: int = 7, env: str | None = None
) -> dict[str, Any]:
    """成本与运行看板数据：只读指标表，不调模型、不重跑沙箱。"""
    ip = client_ip(request, settings.web_trust_proxy)
    _check_rate(ip, "metrics")
    expected = settings.web_metrics_token
    if expected:
        supplied = request.headers.get("x-metrics-token") or ""
        if not secrets.compare_digest(supplied, expected):
            raise HTTPException(
                status_code=401,
                detail={"code": ERR_METRICS_UNAUTHORIZED, "message": "缺少或错误的口令"},
            )
    if not settings.web_state_dsn:
        raise HTTPException(
            status_code=503,
            detail={"code": ERR_METRICS_UNAVAILABLE, "message": "未配置状态库，指标不可用"},
        )
    try:
        return build_metrics_summary(settings.web_state_dsn, days=days, env=env)
    except MetricsUnavailableError as exc:
        raise HTTPException(
            status_code=503, detail={"code": ERR_METRICS_UNAVAILABLE, "message": str(exc)}
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail={"code": ERR_INVALID_WINDOW, "message": str(exc)}
        ) from exc



@app.get("/api/meta")
def meta() -> dict[str, Any]:
    """数据集口径与会话持久化能力；页面据此明示「演示裁剪 / 评测全量」与刷新语义。"""
    persistent = graph_enabled(settings)
    try:
        info = probe_snapshot(settings.sqlmate_dsn)
    except SnapshotProbeError:
        return {
            "demo_trimmed": None,
            "snapshot_id": None,
            "note": "快照信息暂不可用",
            "session_persistent": persistent,
        }
    return {
        "demo_trimmed": info.demo,
        "snapshot_id": info.snapshot_id,
        "created_at": info.created_at,
        "note": (
            "演示裁剪数据：geolocation 去重并限制订单时间范围，评测结论基于全量快照"
            if info.demo
            else "全量快照：与评测使用同一份数据"
        ),
        "session_persistent": persistent,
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
    if settings.web_d22_enabled:
        _check_rate(ip, "d22")
        return _demo_response(_bearer_token(request), payload)
    _check_rate(ip, payload.session_id or "anon")
    if _budget_exhausted(ip):
        note_budget_blocked()
        return _sse_response(
            _error_events(payload.session_id, ERR_BUDGET_EXHAUSTED, "今日模型用量已达上限，请明天再试")
        )
    question = payload.question.strip()
    if not question:
        return _sse_response(_error_events(payload.session_id, ERR_EMPTY_QUESTION, "问题不能为空"))

    if graph_enabled(settings):
        session_id = (
            payload.session_id
            if valid_session_id(payload.session_id)
            else uuid.uuid4().hex[:12]
        )
        set_session_id(session_id)
        prune_sessions_if_due(settings)
        return _sse_response(
            _graph_ask_events(
                session_id, question, payload.customer_unique_id, ip=ip
            )
        )

    session = store.ensure(payload.session_id)
    set_session_id(session.session_id)
    store.remember_question(session, question, payload.customer_unique_id)
    store.set_pending(session, None)
    return _sse_response(_ask_events(session, ip))


@app.post("/api/answer")
def answer(request: Request, payload: AnswerRequest) -> StreamingResponse:
    ip = client_ip(request, settings.web_trust_proxy)
    if settings.web_d22_enabled:
        _check_rate(ip, "d22")
        return _demo_response(_bearer_token(request), payload)
    _check_rate(ip, payload.session_id)
    if _budget_exhausted(ip):
        note_budget_blocked()
        return _sse_response(
            _error_events(payload.session_id, ERR_BUDGET_EXHAUSTED, "今日模型用量已达上限，请明天再试")
        )
    if graph_enabled(settings):
        set_session_id(payload.session_id)
        return _sse_response(
            _graph_answer_events(
                payload.session_id, payload.slot, payload.option_id, ip=ip
            )
        )

    session = store.get(payload.session_id)
    if session is None:
        note_error_code(ERR_SESSION_NOT_FOUND)
        return _sse_response(
            _error_events(payload.session_id, ERR_SESSION_NOT_FOUND, "会话已失效，请重新提问")
        )
    set_session_id(session.session_id)

    pending = store.pending(session)
    if pending is None:
        note_error_code(ERR_NO_PENDING_CLARIFICATION)
        return _sse_response(
            _error_events(session.session_id, ERR_NO_PENDING_CLARIFICATION, "当前没有待确认的澄清问题")
        )
    if payload.slot != pending.slot:
        note_error_code(ERR_SLOT_MISMATCH)
        return _sse_response(
            _error_events(session.session_id, ERR_SLOT_MISMATCH, "澄清槽位与当前问题不一致")
        )
    option_ids = {option["id"] for option in pending.options}
    if payload.option_id not in option_ids:
        note_error_code(ERR_INVALID_OPTION)
        return _sse_response(
            _error_events(session.session_id, ERR_INVALID_OPTION, "选项不在澄清协议内")
        )
    return _sse_response(_answer_events(session, pending, payload.option_id, ip))


def _bearer_token(request: Request) -> str | None:
    headers = request.headers.getlist("authorization")
    if len(headers) != 1:
        return None
    scheme, _, token = headers[0].partition(" ")
    return token if scheme.lower() == "bearer" and token else None


def _demo_response(token: str | None, payload: AskRequest | AnswerRequest) -> StreamingResponse:
    try:
        access = DemoAccess(settings)
        if isinstance(payload, AskRequest):
            prune_sessions_if_due(settings)
            outcome = access.begin_query(token, payload.question, payload.session_id, payload.customer_unique_id)
        else:
            outcome = access.resume_clarification(
                token, payload.session_id, payload.interaction_id, payload.slot, payload.option_id,
            )
    except SessionGraphError as exc:
        note_error_code(exc.code)
        events = _error_events(None, exc.code, exc.message)
    else:
        set_session_id(outcome.session_id)
        events = _demo_events(outcome)
    headers = {**SSE_HEADERS, "Cache-Control": "no-store"}
    return StreamingResponse(events, media_type="text/event-stream", headers=headers)


def _demo_events(outcome: DemoOutcome) -> Iterator[str]:
    context = {"session_id": outcome.session_id, "interaction_id": outcome.interaction_id}
    yield sse_event(SSE_SESSION, {**context, "created_at": time.time()})
    if outcome.pending is not None:
        yield sse_event(SSE_CLARIFICATION, {**context, **outcome.pending.to_dict()})
        yield sse_event(SSE_DONE, {**context, "final_turn": 1, "terminated_reason": "pending_clarification",
                                  "needs_clarification": True})
        return
    execution = outcome.execution
    if execution is None or not execution.ok:
        yield from _error_events(outcome.session_id, ERR_INTERNAL, "查询执行失败，请稍后重试")
        return
    yield sse_event(SSE_RESULT, {**context, "turn": 1, **result_payload(execution)})
    yield sse_event(SSE_CHART, {**context, "turn": 1, **build_chart(execution.columns, execution.rows).to_dict()})
    yield sse_event(SSE_DONE, {**context, "final_turn": 1, "terminated_reason": "completed",
                              "needs_clarification": False})


def _preference_access(request: Request) -> DemoAccess:
    if not settings.web_d22_enabled:
        raise HTTPException(status_code=404, detail="偏好管理不可用")
    _check_rate(client_ip(request, settings.web_trust_proxy), "d22")
    return DemoAccess(settings)


@app.get("/api/preferences")
def view_preferences(request: Request) -> JSONResponse:
    values = _preference_access(request).view_preferences(_bearer_token(request))
    if values is None:
        raise HTTPException(status_code=403, detail="偏好操作未获授权")
    return JSONResponse({"preferences": values}, headers={"Cache-Control": "no-store"})


@app.post("/api/preferences/propose")
def propose_preference(request: Request, payload: PreferenceProposal) -> dict[str, str]:
    access = _preference_access(request)
    try:
        confirmation = access.propose_preference(
            _bearer_token(request), payload.session_id, payload.interaction_id, payload.key, payload.value,
        )
    except SessionNotFound:
        confirmation = None
    if confirmation is None:
        raise HTTPException(status_code=404, detail="偏好交互已失效或不可用")
    return {"confirmation_id": confirmation}


@app.post("/api/preferences/confirm")
def confirm_preference(request: Request, payload: PreferenceConfirmation) -> dict[str, bool]:
    access = _preference_access(request)
    try:
        confirmed = access.confirm_preference(_bearer_token(request), payload.session_id, payload.confirmation_id)
    except SessionNotFound:
        confirmed = False
    if not confirmed:
        raise HTTPException(status_code=404, detail="偏好交互已失效或不可用")
    return {"ok": True}


@app.post("/api/preferences/reject")
def reject_preference(request: Request, payload: PreferenceConfirmation) -> dict[str, bool]:
    access = _preference_access(request)
    try:
        rejected = access.reject_preference(_bearer_token(request), payload.session_id, payload.confirmation_id)
    except SessionNotFound:
        rejected = False
    if not rejected:
        raise HTTPException(status_code=404, detail="偏好交互已失效或不可用")
    return {"ok": True}


@app.post("/api/preferences/delete")
def delete_preference(request: Request, payload: PreferenceDeletion) -> dict[str, bool]:
    if not _preference_access(request).delete_preference(_bearer_token(request), payload.key):
        raise HTTPException(status_code=403, detail="偏好操作未获授权")
    return {"ok": True}


def _graph_ask_events(
    session_id: str,
    question: str,
    customer_unique_id: str | None,
    *,
    ip: str,
) -> Iterator[str]:
    """图入口首问：跑完即终态，或挂在澄清中断处只下发待作答载荷。"""
    yield sse_event(SSE_SESSION, {"session_id": session_id, "created_at": time.time()})

    def worker(on_phase: Callable[[AgentPhase], None]) -> GraphOutcome:
        return run_question(
            settings, session_id, question, customer_unique_id, on_phase=on_phase
        )

    box = yield from _stream_phases(session_id, worker)
    outcome = box.get("value")
    if not isinstance(outcome, GraphOutcome):
        yield from _stream_error(session_id, box.get("error"))
        return

    if outcome.result is None:
        first = outcome.first
        pending = outcome.pending
        if first is not None:
            _record_first_metrics(first)
            _consume_tokens(ip, _first_tokens(first))
        if pending is None:
            yield from _stream_error(session_id, RuntimeError("澄清载荷缺失"))
            return
        yield from _pending_events(session_id, pending)
        return

    _consume_tokens(ip, _result_tokens(outcome.result))
    _record_result_metrics(outcome.result, count_detection=True)
    yield from _result_events(session_id, outcome.result, pending=None)


def _pending_events(session_id: str, pending: PendingClarification) -> Iterator[str]:
    yield sse_event(SSE_CLARIFICATION, {"session_id": session_id, **pending.to_dict()})
    yield sse_event(
        SSE_DONE,
        {"session_id": session_id, "final_turn": 1,
         "terminated_reason": "pending_clarification", "needs_clarification": True},
    )


def _graph_answer_events(
    session_id: str,
    slot: str,
    option_id: str,
    *,
    ip: str,
) -> Iterator[str]:
    """图入口作答：校验会话 / 槽位 / 选项后从持久化中断点续跑。"""
    yield sse_event(SSE_SESSION, {"session_id": session_id, "created_at": time.time()})

    def worker(on_phase: Callable[[AgentPhase], None]) -> GraphOutcome:
        return resume_question(settings, session_id, slot, option_id, on_phase=on_phase)

    box = yield from _stream_phases(session_id, worker)
    outcome = box.get("value")
    if not isinstance(outcome, GraphOutcome) or outcome.result is None:
        yield from _stream_error(session_id, box.get("error"))
        return

    charged = outcome.result.turns[1:] if outcome.planning else outcome.result.turns
    _consume_tokens(ip, sum((turn.tokens or {}).get("total_tokens", 0) for turn in charged))
    # 检测成本已在首问请求计入，续跑不重复计数。
    _record_result_metrics(outcome.result, count_detection=False, skip_first=outcome.planning)
    yield from _result_events(session_id, outcome.result, pending=None)


def _stream_error(session_id: str, error: object) -> Iterator[str]:
    """把工作线程的异常转成结构化错误事件；非预期异常只回通用错误。"""
    if isinstance(error, SessionGraphError):
        note_error_code(error.code)
        yield sse_event(
            SSE_ERROR,
            {"session_id": session_id, "code": error.code, "message": error.message},
        )
        return
    yield sse_event(
        SSE_ERROR,
        {
            "session_id": session_id,
            "code": ERR_INTERNAL,
            "message": "服务内部错误，请稍后重试",
        },
    )


def _ask_events(session: Session, ip: str) -> Iterator[str]:
    yield sse_event(
        SSE_SESSION,
        {"session_id": session.session_id, "created_at": session.created_at},
    )

    if settings.planning_enabled:
        yield from _memory_planning_events(session, PlanningLimits.from_settings(settings), ip)
        return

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
        SSE_SESSION,
        {"session_id": session.session_id, "created_at": session.created_at},
    )

    if pending.first is not None and pending.planning_limits is not None:
        yield from _memory_planning_events(
            session, pending.planning_limits, ip, first=pending.first, option_id=option_id,
        )
        return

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


def _memory_planning_events(
    session: Session,
    limits: PlanningLimits,
    ip: str,
    *,
    first: FirstTurn | None = None,
    option_id: str | None = None,
) -> Iterator[str]:
    question = session.question or ""
    kwargs: dict[str, Any] = {
        "customer_unique_id": session.customer_unique_id,
        "statement_timeout_ms": settings.web_sandbox_timeout_ms,
        "max_rows": settings.web_sandbox_max_rows,
        "planning_limits": limits,
        "knowledge_lookup": KnowledgeLookup(settings) if settings.knowledge_enabled else None,
    }

    def worker(on_phase: Callable[[AgentPhase], None]) -> FirstTurn | ClarifyResult:
        if first is None:
            return run_first_turn(question, on_phase=on_phase, **kwargs)
        return continue_after_choice(
            question, first, option_id, state=AgentState(on_transition=on_phase), **kwargs,
        )

    box = yield from _stream_phases(session.session_id, worker)
    outcome = box.get("value")
    if isinstance(outcome, FirstTurn) and outcome.question is not None:
        _record_first_metrics(outcome)
        _consume_tokens(ip, _first_tokens(outcome))
        pending = replace(
            PendingClarification.from_question(outcome.question, outcome.detection),
            first=outcome, planning_limits=limits,
        )
        store.set_pending(session, pending)
        yield from _pending_events(session.session_id, pending)
        return

    result = outcome.result if isinstance(outcome, FirstTurn) else outcome
    if not isinstance(result, ClarifyResult):
        yield from _stream_error(session.session_id, box.get("error"))
        return
    _record_result_metrics(result, count_detection=first is None, skip_first=first is not None)
    charged = result.turns if first is None else result.turns[1:]
    _consume_tokens(ip, sum((turn.tokens or {}).get("total_tokens", 0) for turn in charged))
    store.add_history(session, result.to_dict())
    store.set_pending(session, None)
    yield from _result_events(session.session_id, result, pending=None)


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
    """内存实现：在线程里跑运行内核，主线程按队列顺序转发阶段事件。"""

    def worker(on_phase: Callable[[AgentPhase], None]) -> ClarifyResult:
        knowledge_kwargs: dict[str, Any] = (
            {"knowledge_lookup": KnowledgeLookup(settings)} if settings.knowledge_enabled else {}
        )
        return run_clarification(
            question,
            answer_callback=answer_callback,
            business_semantics=True,
            customer_unique_id=customer_unique_id,
            detection=detection,
            on_phase=on_phase,
            statement_timeout_ms=settings.web_sandbox_timeout_ms,
            max_rows=settings.web_sandbox_max_rows,
            **knowledge_kwargs,
        )

    box = yield from _stream_phases(session.session_id, worker)
    result = box.get("value")
    if not isinstance(result, ClarifyResult):
        logger.error(
            "clarification worker failed session=%s error=%r",
            session.session_id,
            box.get("error"),
        )
        yield sse_event(
            SSE_ERROR,
            {
                "session_id": session.session_id,
                "code": ERR_INTERNAL,
                "message": "服务内部错误，请稍后重试",
            },
        )
        return

    _consume_tokens(ip, _result_tokens(result))
    _record_result_metrics(result, count_detection=detection is None)
    pending = _pending_for(result) if allow_clarification else None
    store.add_history(session, result.to_dict())
    store.set_pending(session, pending)
    yield from _result_events(session.session_id, result, pending=pending)


def _stream_phases(
    session_id: str,
    worker: Callable[[Callable[[AgentPhase], None]], Any],
) -> Generator[str, None, dict[str, Any]]:
    """在线程里跑 ``worker``，主线程转发阶段事件并返回其执行结果。

    返回 ``{"value": 结果}`` 或 ``{"error": 异常}``；心跳帧避免长任务连接被中间层断开。
    """
    events: queue.Queue[dict[str, Any] | None] = queue.Queue()
    box: dict[str, Any] = {}

    def on_phase(phase: AgentPhase) -> None:
        events.put({"data": {"phase": phase.value}})

    def run() -> None:
        try:
            box["value"] = worker(on_phase)
        except Exception as exc:
            logger.exception("session worker failed session=%s", session_id)
            box["error"] = exc
        finally:
            events.put(None)

    thread = threading.Thread(target=run, name="sqlmate-ask", daemon=True)
    thread.start()
    while True:
        try:
            item = events.get(timeout=HEARTBEAT_S)
        except queue.Empty:
            yield sse_comment()
            continue
        if item is None:
            break
        yield sse_event(SSE_PHASE, {"session_id": session_id, **item["data"]})
    thread.join()
    return box


def _result_events(
    session_id: str,
    result: ClarifyResult,
    *,
    pending: PendingClarification | None,
) -> Iterator[str]:
    yield sse_event(SSE_TURN, {"session_id": session_id, "result": result.to_dict()})

    final_turn = result.turns[result.final_turn - 1] if result.turns else None
    execution = final_turn.execution if final_turn is not None else None
    if final_turn is not None and execution is not None:
        yield sse_event(
            SSE_RESULT,
            {"session_id": session_id, "turn": final_turn.turn, **result_payload(execution)},
        )
        chart = (
            build_chart(execution.columns, execution.rows)
            if execution.ok
            else ChartSpec("table", "rule", None, "execution_failed")
        )
    else:
        yield sse_event(
            SSE_RESULT,
            {
                "session_id": session_id,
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
        SSE_EXPLAIN,
        {
            "session_id": session_id,
            "turn": result.final_turn,
            "summary": summary,
            "trace": trace_sql(final_turn.sql if final_turn is not None else "").to_dict(),
        },
    )
    yield sse_event(
        SSE_CHART,
        {
            "session_id": session_id,
            "turn": result.final_turn,
            **chart.to_dict(),
        },
    )

    if pending is not None:
        yield sse_event(
            SSE_CLARIFICATION,
            {"session_id": session_id, **pending.to_dict()},
        )

    yield sse_event(
        SSE_DONE,
        {
            "session_id": session_id,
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
    knowledge = result.turns[0].knowledge if result.turns else None
    question = ground_options(build_question(detection.slot), knowledge)
    return PendingClarification.from_question(question, detection)


def _error_events(session_id: str | None, code: str, message: str) -> Iterator[str]:
    yield sse_event(SSE_ERROR, {"session_id": session_id, "code": code, "message": message})


def _sse_response(events: Iterator[str]) -> StreamingResponse:
    return StreamingResponse(events, media_type="text/event-stream", headers=SSE_HEADERS)
