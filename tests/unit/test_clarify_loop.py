"""M2 澄清编排循环（阶段 4.2）：轮次、降级、max_turns 与泄漏边界。"""

from __future__ import annotations

import json
from pathlib import Path

from sqlmate.agent.clarify import loop as loop_module
from sqlmate.agent.clarify.loop import (
    MAX_TURNS,
    TERM_CLARIFIED,
    TERM_DEGRADED,
    TERM_MAX_TURNS,
    TERM_NO_CLARIFY,
    continue_after_choice,
    run_clarification,
    run_first_turn,
)
from sqlmate.agent.clarify.detect import DetectionResult
from sqlmate.agent.generate import Generation
from sqlmate.agent.state import AgentPhase
from sqlmate.execution.sandbox import SandboxResult

AGENT_DIR = Path(__file__).resolve().parents[2] / "sqlmate" / "agent"


def _result(rows, columns=("n",)) -> SandboxResult:
    return SandboxResult(
        ok=True,
        columns=list(columns),
        rows=list(rows),
        row_count=len(rows),
    )


def _failed(code: str = "syntax_error") -> SandboxResult:
    return SandboxResult(ok=False, error_code=code, error_message="boom")


def _divergent(slot: str = "sales_amount") -> DetectionResult:
    return DetectionResult(slot=slot, divergent=True, reason="divergent")


def _no_clarify(reason: str = "classifier_abstain") -> DetectionResult:
    return DetectionResult(slot=None, divergent=False, reason=reason)


class _RecordingGenerator:
    """记录每次 generate_sql 收到的 clarification，按 marker 返回不同 SQL。"""

    def __init__(self, marker: str = "freight_value", hit_sql: str = "SELECT 100", miss_sql: str = "SELECT 1"):
        self.marker = marker
        self.hit_sql = hit_sql
        self.miss_sql = miss_sql
        self.clarifications: list[str | None] = []
        self.business_semantics: list[bool] = []

    def __call__(self, question, model=None, customer_unique_id=None, *, business_semantics=False, clarification=None):
        self.clarifications.append(clarification)
        self.business_semantics.append(business_semantics)
        sql = self.hit_sql if (clarification and self.marker in clarification) else self.miss_sql
        return Generation(sql=sql, raw=sql, latency_s=0.01, tokens={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2})


def _patch_detect(monkeypatch, result):
    monkeypatch.setattr(loop_module, "detect_ambiguity", lambda question, **kw: result)


def _patch_execute(monkeypatch, hit_value=100):
    def fake(sql):
        return _result([(hit_value,)]) if str(hit_value) in sql else _result([(1,)])
    monkeypatch.setattr(loop_module, "execute_sql", fake)


def test_no_clarify_uses_baseline_and_skips_callback(monkeypatch):
    _patch_detect(monkeypatch, _no_clarify())
    gen = _RecordingGenerator()
    monkeypatch.setattr(loop_module, "generate_sql", gen)
    _patch_execute(monkeypatch)

    called = {"n": 0}

    def cb(q):
        called["n"] += 1
        return "with_freight"

    result = run_clarification("销售总额是多少？", answer_callback=cb)

    assert result.terminated_reason == TERM_NO_CLARIFY
    assert len(result.turns) == 1
    assert result.final_turn == 1
    assert result.final_sql == "SELECT 1"
    assert result.first_ex is None  # 运行内核不判 EX
    assert result.final_ex is None  # 运行内核不判 EX
    assert called["n"] == 0  # 不追问时回调不被调用
    assert gen.clarifications == [None]  # 基线轮无澄清段


def test_clarified_turn_selects_executable_answer_without_gold(monkeypatch):
    _patch_detect(monkeypatch, _divergent("sales_amount"))
    gen = _RecordingGenerator()
    monkeypatch.setattr(loop_module, "generate_sql", gen)
    _patch_execute(monkeypatch)

    result = run_clarification(
        "销售总额是多少？",
        answer_callback=lambda q: "with_freight",
    )

    assert result.terminated_reason == TERM_CLARIFIED
    assert len(result.turns) == 2
    assert result.final_turn == 2
    assert result.first_ex is None  # 运行内核不判 EX
    assert result.final_ex is None  # 运行内核不判 EX
    assert result.turns[0].asked_slot is None
    assert result.turns[0].answer is None
    assert result.turns[1].asked_slot == "sales_amount"
    assert result.turns[1].answer == "with_freight"
    assert result.turns[1].sql == "SELECT 100"
    # 基线轮 clarification=None，澄清轮注入了所选解释
    assert gen.clarifications[0] is None
    assert gen.clarifications[1] is not None and "freight_value" in gen.clarifications[1]


def test_callback_abstain_degrades_to_baseline(monkeypatch):
    _patch_detect(monkeypatch, _divergent())
    gen = _RecordingGenerator()
    monkeypatch.setattr(loop_module, "generate_sql", gen)
    _patch_execute(monkeypatch)

    result = run_clarification(
        "销售总额是多少？",
        answer_callback=lambda q: None,
    )

    assert result.terminated_reason == TERM_DEGRADED
    assert len(result.turns) == 1  # 弃权不做重生成
    assert result.final_turn == 1
    assert result.final_ex is None  # 运行内核不判 EX


def test_wrong_slot_simulator_abstains_so_baseline_is_not_overwritten(monkeypatch):
    """wrong_slot（Clear/Edge 被误追问或问错槽位）时模拟器弃权，循环不生成澄清轮，
    终态保持首轮：既不覆盖首轮正确答案，也不巧合修对。锁定 G4 修复。"""
    from sqlmate.evaluation.clarify.user_simulator import (
        OUTCOME_WRONG_SLOT,
        UserSimulator,
    )
    from sqlmate.evaluation.dataset.dataset import EvalSample

    _patch_detect(monkeypatch, _divergent("sales_amount"))
    gen = _RecordingGenerator()
    monkeypatch.setattr(loop_module, "generate_sql", gen)
    # 基线 SQL "SELECT 1" 与 gold [(1,)] 等价 → 首轮即正确
    _patch_execute(monkeypatch, hit_value=1)

    sample = EvalSample(
        id="edge_001", question="销售额是多少？", gold_sql="SELECT 1", category="edge"
    )
    sim = UserSimulator(sample)

    result = run_clarification(
        "销售额是多少？", answer_callback=sim
    )

    assert sim.last_outcome == OUTCOME_WRONG_SLOT
    assert result.terminated_reason == TERM_DEGRADED
    assert len(result.turns) == 1  # 弃权不做重生成
    assert result.final_turn == 1
    assert result.final_sql == "SELECT 1"  # 首轮正确答案未被覆盖
    assert result.final_ex is None  # 运行内核不判 EX
    assert all(turn.asked_slot is None for turn in result.turns)
    assert gen.clarifications == [None]  # 仅基线轮，无澄清段注入


def test_callback_exception_degrades(monkeypatch):
    _patch_detect(monkeypatch, _divergent())
    gen = _RecordingGenerator()
    monkeypatch.setattr(loop_module, "generate_sql", gen)
    _patch_execute(monkeypatch)

    def boom(q):
        raise RuntimeError("user gone")

    result = run_clarification("销售总额是多少？", answer_callback=boom)
    assert result.terminated_reason == TERM_DEGRADED
    assert len(result.turns) == 1
    assert result.final_turn == 1


def test_callback_invalid_option_id_degrades(monkeypatch):
    _patch_detect(monkeypatch, _divergent())
    gen = _RecordingGenerator()
    monkeypatch.setattr(loop_module, "generate_sql", gen)
    _patch_execute(monkeypatch)

    result = run_clarification(
        "销售总额是多少？",
        answer_callback=lambda q: "not_a_real_option",
    )
    assert result.terminated_reason == TERM_DEGRADED
    assert len(result.turns) == 1


def test_clarification_execution_failure_falls_back_to_baseline(monkeypatch):
    _patch_detect(monkeypatch, _divergent())
    gen = _RecordingGenerator()
    monkeypatch.setattr(loop_module, "generate_sql", gen)

    def fake_execute(sql):
        # 基线成功，澄清轮生成的 SQL 执行失败
        return _failed() if "100" in sql else _result([(1,)])

    monkeypatch.setattr(loop_module, "execute_sql", fake_execute)

    result = run_clarification(
        "销售总额是多少？",
        answer_callback=lambda q: "with_freight",
    )

    assert result.terminated_reason == TERM_DEGRADED
    assert len(result.turns) == 2  # 失败的澄清轮仍记录在轨迹里
    assert result.turns[1].execution_ok is False
    assert result.turns[1].ex is None
    assert result.final_turn == 1  # 终态回退基线
    assert result.final_sql == "SELECT 1"


def test_max_turns_one_disables_clarification(monkeypatch):
    _patch_detect(monkeypatch, _divergent())
    gen = _RecordingGenerator()
    monkeypatch.setattr(loop_module, "generate_sql", gen)
    _patch_execute(monkeypatch)
    called = {"n": 0}

    result = run_clarification(
        "销售总额是多少？",
        answer_callback=lambda q: (called.__setitem__("n", called["n"] + 1), "with_freight")[1],
        max_turns=1,
    )

    assert result.terminated_reason == TERM_MAX_TURNS
    assert len(result.turns) == 1
    assert called["n"] == 0  # 没轮次做澄清，回调不调用


def test_detect_exception_degrades_to_baseline(monkeypatch):
    def boom(question, **kw):
        raise RuntimeError("gateway down")

    monkeypatch.setattr(loop_module, "detect_ambiguity", boom)
    gen = _RecordingGenerator()
    monkeypatch.setattr(loop_module, "generate_sql", gen)
    _patch_execute(monkeypatch)

    result = run_clarification("销售总额是多少？", answer_callback=lambda q: "with_freight")
    assert result.detection is None
    assert result.terminated_reason == TERM_NO_CLARIFY
    assert len(result.turns) == 1


def test_generation_exception_recorded_as_failed_turn(monkeypatch):
    _patch_detect(monkeypatch, _divergent())

    def boom_generate(question, model=None, customer_unique_id=None, *, business_semantics=False, clarification=None):
        if clarification and "freight_value" in clarification:
            raise RuntimeError("model overloaded")
        return Generation(sql="SELECT 1", raw="SELECT 1", latency_s=0.01, tokens=None)

    monkeypatch.setattr(loop_module, "generate_sql", boom_generate)
    _patch_execute(monkeypatch)

    result = run_clarification(
        "销售总额是多少？",
        answer_callback=lambda q: "with_freight",
    )
    assert len(result.turns) == 2
    assert result.turns[1].execution_ok is False
    assert result.turns[1].error_code == "llm_error: RuntimeError"
    assert result.terminated_reason == TERM_DEGRADED
    assert result.final_turn == 1


def test_without_gold_ex_is_none(monkeypatch):
    _patch_detect(monkeypatch, _divergent())
    gen = _RecordingGenerator()
    monkeypatch.setattr(loop_module, "generate_sql", gen)
    _patch_execute(monkeypatch)

    result = run_clarification("销售总额是多少？", answer_callback=lambda q: "with_freight")
    assert result.turns[0].ex is None
    assert result.turns[1].ex is None
    assert result.final_ex is None


def test_result_is_deterministic(monkeypatch):
    _patch_detect(monkeypatch, _divergent("sales_amount"))
    monkeypatch.setattr(loop_module, "generate_sql", _RecordingGenerator())
    _patch_execute(monkeypatch)

    def cb(q):
        return "with_freight"

    first = run_clarification("销售总额是多少？", answer_callback=cb)
    second = run_clarification("销售总额是多少？", answer_callback=cb)

    assert first.final_sql == second.final_sql == "SELECT 100"
    assert first.final_ex is second.final_ex is None
    assert first.terminated_reason == second.terminated_reason == TERM_CLARIFIED
    assert [t.sql for t in first.turns] == ["SELECT 1", "SELECT 100"]
    assert [t.sql for t in first.turns] == [t.sql for t in second.turns]
    # 同问题 + 同作答下，追问槽位与所选选项也必须确定
    assert [t.asked_slot for t in first.turns] == [t.asked_slot for t in second.turns]
    assert [t.answer for t in first.turns] == [t.answer for t in second.turns]


def test_max_turns_default_is_two():
    assert MAX_TURNS == 2


def test_max_turns_below_one_rejected():
    import pytest

    with pytest.raises(ValueError):
        run_clarification("q", answer_callback=lambda q: None, max_turns=0)


def test_result_serializes_to_json(monkeypatch):
    _patch_detect(monkeypatch, _divergent())
    monkeypatch.setattr(loop_module, "generate_sql", _RecordingGenerator())
    _patch_execute(monkeypatch)

    result = run_clarification(
        "销售总额是多少？",
        answer_callback=lambda q: "with_freight",
    )
    payload = result.to_dict()
    # 可 JSON 序列化，无 datetime / dataclass 残留
    json.dumps(payload)
    assert payload["version"] == "v2"
    assert payload["final_turn"] == 2
    assert len(payload["turns"]) == 2
    assert payload["turns"][1]["asked_slot"] == "sales_amount"
    assert payload["turns"][1]["answer"] == "with_freight"


def test_clarification_prompt_uses_only_selected_interpretation(monkeypatch):
    _patch_detect(monkeypatch, _divergent("sales_amount"))
    gen = _RecordingGenerator()
    monkeypatch.setattr(loop_module, "generate_sql", gen)
    _patch_execute(monkeypatch)

    run_clarification(
        "销售总额是多少？",
        answer_callback=lambda q: "goods_only",  # 选不含运费
    )
    clar = gen.clarifications[1]
    assert clar is not None
    # 选中的 goods_only 解释在 prompt 里
    assert "不含运费" in clar
    # 候选 SQL 不会反向拼进 prompt
    assert "SELECT" not in clar


def test_agent_runtime_does_not_import_clarify_oracle():
    """生成链路不得导入评测侧的意图映射（oracle 只允许 4.3 模拟器读取）。

    只检查 Import / ImportFrom 语句；docstring 中的文字引用（如 clarify.py
    说明 oracle 所在模块）不算违规。
    """
    import ast

    offenders: list[str] = []
    for path in AGENT_DIR.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                if any("clarify_oracle" in (alias.name or "") for alias in node.names):
                    offenders.append(path.name)
            elif isinstance(node, ast.ImportFrom):
                if node.module and "clarify_oracle" in node.module:
                    offenders.append(path.name)
    assert offenders == []


def test_result_serialization_keeps_detection_and_rounds_latency(monkeypatch):
    _patch_detect(monkeypatch, _divergent())
    monkeypatch.setattr(
        loop_module, "generate_sql",
        lambda *args, **kwargs: Generation(sql="SELECT 1", raw="SELECT 1", latency_s=0.12345),
    )
    _patch_execute(monkeypatch)
    result = run_clarification("销售额？", answer_callback=lambda q: "goods_only")
    payload = result.to_dict()
    assert payload["detection"]["slot"] == "sales_amount"
    assert payload["detection"]["divergent"] is True
    assert payload["turns"][0]["latency_s"] == 0.123


def test_precomputed_detection_skips_detector_and_emits_phase(monkeypatch):
    """服务层二次请求复用检测：不重跑检测，阶段回调与状态历史一致。"""

    def boom(*args, **kwargs):
        raise AssertionError("传入 detection 时不应重跑检测")

    monkeypatch.setattr(loop_module, "detect_ambiguity", boom)
    gen = _RecordingGenerator()
    monkeypatch.setattr(loop_module, "generate_sql", gen)
    _patch_execute(monkeypatch)

    phases: list[AgentPhase] = []
    detection = _divergent("sales_amount")
    result = run_clarification(
        "销售总额是多少？",
        answer_callback=lambda q: "with_freight",
        detection=detection,
        on_phase=phases.append,
    )

    assert result.detection is detection
    assert result.terminated_reason == TERM_CLARIFIED
    assert len(result.turns) == 2
    assert AgentPhase.DETECTING not in phases
    assert phases == list(result.state_history[1:])


def test_precomputed_non_divergent_detection_keeps_baseline(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("传入 detection 时不应重跑检测")

    monkeypatch.setattr(loop_module, "detect_ambiguity", boom)
    monkeypatch.setattr(loop_module, "generate_sql", _RecordingGenerator())
    _patch_execute(monkeypatch)

    called = {"n": 0}

    def cb(question):
        called["n"] += 1
        return "with_freight"

    result = run_clarification(
        "销售额是多少？",
        answer_callback=cb,
        detection=_no_clarify(),
    )
    assert result.terminated_reason == TERM_NO_CLARIFY
    assert len(result.turns) == 1
    assert called["n"] == 0


def test_staged_resume_matches_single_call_without_rerunning_first_turn(monkeypatch):
    """图编排续跑：首轮只生成一次，续跑结果与单请求回调式一致（轨迹分两段）。"""
    _patch_detect(monkeypatch, _divergent())
    staged_gen = _RecordingGenerator()
    monkeypatch.setattr(loop_module, "generate_sql", staged_gen)
    _patch_execute(monkeypatch)

    first = run_first_turn("销售总额是多少？")
    assert first.result is None
    assert first.question is not None
    assert first.question.slot == "sales_amount"
    assert len(staged_gen.clarifications) == 1  # 首轮只生成一次

    staged = continue_after_choice("销售总额是多少？", first, "with_freight")
    assert len(staged_gen.clarifications) == 2  # 只追加澄清轮
    assert staged.terminated_reason == TERM_CLARIFIED

    callback_gen = _RecordingGenerator()
    monkeypatch.setattr(loop_module, "generate_sql", callback_gen)
    callback_path = run_clarification(
        "销售总额是多少？",
        answer_callback=lambda q: "with_freight",
    )

    staged_payload = staged.to_dict()
    staged_payload.pop("state_history")
    callback_payload = callback_path.to_dict()
    callback_payload.pop("state_history")
    assert staged_payload == callback_payload


def test_generate_turn_forwards_exec_limits_only_when_configured(monkeypatch):
    calls = []

    def fake(sql, **kwargs):
        calls.append((sql, kwargs))
        return _result([(1,)])

    monkeypatch.setattr(loop_module, "execute_sql", fake)
    _patch_detect(monkeypatch, _no_clarify())
    monkeypatch.setattr(loop_module, "generate_sql", _RecordingGenerator())

    run_clarification("销售总额是多少？", answer_callback=lambda q: "x")
    run_clarification(
        "销售总额是多少？", answer_callback=lambda q: "x",
        statement_timeout_ms=300, max_rows=20,
    )

    assert calls == [
        ("SELECT 1", {}),
        ("SELECT 1", {"statement_timeout_ms": 300, "max_rows": 20}),
    ]


def test_staged_resume_replays_terminal_first_turn_without_regeneration(monkeypatch):
    """首轮已终态时续跑直接复用结果，不触发任何额外生成。"""
    _patch_detect(monkeypatch, _no_clarify())
    gen = _RecordingGenerator()
    monkeypatch.setattr(loop_module, "generate_sql", gen)
    _patch_execute(monkeypatch)

    first = run_first_turn("销售总额是多少？")
    assert first.result is not None
    assert first.question is None

    replayed = continue_after_choice("销售总额是多少？", first, "with_freight")
    assert replayed is first.result
    assert len(gen.clarifications) == 1


def test_staged_resume_degrades_on_invalid_option_without_second_generation(monkeypatch):
    _patch_detect(monkeypatch, _divergent())
    gen = _RecordingGenerator()
    monkeypatch.setattr(loop_module, "generate_sql", gen)
    _patch_execute(monkeypatch)

    first = run_first_turn("销售总额是多少？")
    result = continue_after_choice("销售总额是多少？", first, "not_an_option")

    assert result.terminated_reason == TERM_DEGRADED
    assert result.final_turn == 1
    assert len(gen.clarifications) == 1
