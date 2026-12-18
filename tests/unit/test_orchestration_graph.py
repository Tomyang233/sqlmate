"""在线会话图（阶段 7.3）：中断 / 恢复、不重跑首轮、重启等价与编解码往返。"""

from __future__ import annotations

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from sqlmate.agent.clarify import loop as loop_module
from sqlmate.agent.clarify.detect import DetectionResult
from sqlmate.agent.clarify.loop import TERM_CLARIFIED, TERM_DEGRADED, TERM_NO_CLARIFY
from sqlmate.agent.generate import Generation
from sqlmate.agent.state import AgentPhase
from sqlmate.execution.sandbox import SandboxResult
from sqlmate.orchestration.graph import build_graph
from sqlmate.orchestration.state import decode_first, decode_result, encode_first


class _Generator:
    """记录 clarification 的假生成器：命中运费口径时返回另一条 SQL。"""

    def __init__(self) -> None:
        self.clarifications: list[str | None] = []

    def __call__(self, question, model=None, customer_unique_id=None, *,
                 business_semantics=False, clarification=None):
        self.clarifications.append(clarification)
        sql = "SELECT 100" if (clarification and "freight_value" in clarification) else "SELECT 1"
        return Generation(
            sql=sql, raw=sql, latency_s=0.01,
            tokens={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        )


def _patch_kernel(monkeypatch, detection: DetectionResult, gen: _Generator) -> None:
    monkeypatch.setattr(loop_module, "detect_ambiguity", lambda *args, **kw: detection)
    monkeypatch.setattr(loop_module, "generate_sql", gen)

    def fake_execute(sql: str) -> SandboxResult:
        value = 100 if "100" in sql else 1
        return SandboxResult(ok=True, columns=["n"], rows=[(value,)], row_count=1)

    monkeypatch.setattr(loop_module, "execute_sql", fake_execute)


def _config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


def test_interrupt_then_resume_skips_first_turn(monkeypatch):
    gen = _Generator()
    _patch_kernel(monkeypatch, DetectionResult(slot="sales_amount", divergent=True), gen)
    graph = build_graph(InMemorySaver())
    config = _config("s1")

    interrupted = graph.invoke({"question": "销售总额是多少？"}, config)
    assert len(gen.clarifications) == 1  # 只跑首轮生成
    assert interrupted["result"] is None
    assert interrupted["__interrupt__"][0].value["slot"] == "sales_amount"

    resumed = graph.invoke(Command(resume="with_freight"), config)
    assert len(gen.clarifications) == 2  # 只追加澄清轮，不重跑首轮

    result = decode_result(resumed["result"])
    assert result.terminated_reason == TERM_CLARIFIED
    assert result.final_turn == 2
    assert result.turns[1].execution is not None
    assert result.turns[1].execution.rows == [(100,)]

    expected = loop_module.run_clarification(
        "销售总额是多少？", answer_callback=lambda q: "with_freight"
    )
    assert result.to_dict() == expected.to_dict()  # 含完整 state_history


def test_resume_in_new_graph_instance_simulates_restart(monkeypatch):
    """同一 checkpointer 换图实例（重启 / 另一 worker）也能恢复。"""
    gen = _Generator()
    _patch_kernel(monkeypatch, DetectionResult(slot="sales_amount", divergent=True), gen)
    saver = InMemorySaver()
    config = _config("s-restart")

    build_graph(saver).invoke({"question": "销售总额是多少？"}, config)
    assert len(gen.clarifications) == 1

    resumed = build_graph(saver).invoke(Command(resume="goods_only"), config)
    assert len(gen.clarifications) == 2
    result = decode_result(resumed["result"])
    assert result.terminated_reason == TERM_CLARIFIED
    assert result.turns[1].answer == "goods_only"


def test_non_divergent_question_finishes_without_interrupt(monkeypatch):
    gen = _Generator()
    _patch_kernel(monkeypatch, DetectionResult(slot=None, divergent=False), gen)
    graph = build_graph(InMemorySaver())

    out = graph.invoke({"question": "销售总额是多少？"}, _config("s2"))
    assert "__interrupt__" not in out
    result = decode_result(out["result"])
    assert result.terminated_reason == TERM_NO_CLARIFY
    assert result.final_turn == 1
    assert len(gen.clarifications) == 1


def test_resume_with_invalid_option_degrades_without_regeneration(monkeypatch):
    gen = _Generator()
    _patch_kernel(monkeypatch, DetectionResult(slot="sales_amount", divergent=True), gen)
    graph = build_graph(InMemorySaver())
    config = _config("s3")

    graph.invoke({"question": "销售总额是多少？"}, config)
    resumed = graph.invoke(Command(resume="not_an_option"), config)

    result = decode_result(resumed["result"])
    assert result.terminated_reason == TERM_DEGRADED
    assert result.final_turn == 1
    assert len(gen.clarifications) == 1  # 非法作答不触发第二轮生成
    assert result.state_history[-1] is AgentPhase.FINISHED


def test_first_payload_roundtrip(monkeypatch):
    gen = _Generator()
    _patch_kernel(monkeypatch, DetectionResult(slot="sales_amount", divergent=True), gen)

    from sqlmate.agent.clarify.loop import run_first_turn
    from sqlmate.agent.state import AgentState

    state = AgentState()
    first = run_first_turn("销售总额是多少？", state=state)
    payload = encode_first(first, phases=state.history)
    decoded = decode_first(payload)

    assert decoded.question is not None
    assert decoded.question.slot == "sales_amount"
    assert decoded.turn.execution is not None
    assert decoded.turn.execution.to_dict() == first.turn.execution.to_dict()
    assert decoded.detection is not None
    assert decoded.detection.to_dict() == first.detection.to_dict()
