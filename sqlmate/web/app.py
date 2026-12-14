"""阶段 6.0 会话入口：只暴露 API，前端独立部署。

流程复用评测链路同一套运行内核：``run_clarification`` 负责检测、基线生成与
澄清后重生成，本模块只做三件事——把进度转成 SSE、把轮次结果按
``ClarifyResult.to_dict`` 下发、把最终结果集转成图表。

问答状态仅保存在进程内存（``SessionStore``），刷新或重启即丢；跨请求持久化
恢复归阶段 7（D16），这里不引入图编排框架，也不改动评测链路。
开发期由前端 Vite 代理访问本服务；构建后通过 ``VITE_API_BASE_URL`` 指向部署地址。
"""

from __future__ import annotations

import queue
import threading
from collections.abc import Iterator
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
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
from sqlmate.settings import get_settings

from .charts import ChartSpec, build_chart
from .evidence import RunNotFoundError, build_evidence, list_runs
from .explain import build_summary, trace_sql
from .session import PendingClarification, Session, SessionStore
from .stream import SSE_HEADERS, result_payload, sse_comment, sse_event

HEARTBEAT_S = 15.0

app = FastAPI(title="SQLMate API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin for origin in get_settings().web_cors_origins.split(",") if origin],
    allow_methods=["*"],
    allow_headers=["*"],
)
store = SessionStore()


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


@app.get("/api/evidence/runs")
def evidence_runs() -> dict[str, Any]:
    """能力证据页可选的 run 列表：只含已完成、dev 全量、产物齐全的运行。"""
    return {"runs": list_runs()}


@app.get("/api/evidence")
def evidence(
    run_id: str | None = None, baseline_run_id: str | None = None
) -> dict[str, Any]:
    """只读 artifacts/runs/ 的证据聚合；不调模型、不重跑沙箱。"""
    try:
        return build_evidence(run_id, baseline_run_id)
    except RunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/ask")
def ask(request: AskRequest) -> StreamingResponse:
    question = request.question.strip()
    if not question:
        return _sse_response(_error_events(request.session_id, "empty_question", "问题不能为空"))

    session = store.ensure(request.session_id)
    store.remember_question(session, question, request.customer_unique_id)
    store.set_pending(session, None)
    return _sse_response(_ask_events(session))


@app.post("/api/answer")
def answer(request: AnswerRequest) -> StreamingResponse:
    session = store.get(request.session_id)
    if session is None:
        return _sse_response(
            _error_events(request.session_id, "session_not_found", "会话已失效，请重新提问")
        )

    pending = store.pending(session)
    if pending is None:
        return _sse_response(
            _error_events(session.session_id, "no_pending_clarification", "当前没有待确认的澄清问题")
        )
    if request.slot != pending.slot:
        return _sse_response(
            _error_events(session.session_id, "slot_mismatch", "澄清槽位与当前问题不一致")
        )
    option_ids = {option["id"] for option in pending.options}
    if request.option_id not in option_ids:
        return _sse_response(
            _error_events(session.session_id, "invalid_option", "选项不在澄清协议内")
        )
    return _sse_response(_answer_events(session, pending, request.option_id))


def _ask_events(session: Session) -> Iterator[str]:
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
    )


def _answer_events(
    session: Session,
    pending: PendingClarification,
    option_id: str,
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
    )


def _run_events(
    session: Session,
    question: str,
    customer_unique_id: str | None,
    *,
    detection: DetectionResult | None,
    answer_callback: AnswerCallback,
    allow_clarification: bool,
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
            )
        except Exception as exc:
            outcome["error"] = f"{type(exc).__name__}: {exc}"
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

    error = outcome.get("error")
    if error is not None:
        yield sse_event(
            "error",
            {"session_id": session.session_id, "code": "internal_error", "message": str(error)},
        )
        return

    result = outcome.get("result")
    if not isinstance(result, ClarifyResult):
        yield sse_event(
            "error",
            {"session_id": session.session_id, "code": "internal_error", "message": "运行结果缺失"},
        )
        return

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
