"""M2 单题适配（阶段 4.3.2）：ClarifyResult → EvalItem 转换的轮次选取正确性。

核心断言：``first_attempt`` 固定取 turn 1，``EvalItem`` 顶层按 ``final_turn`` 取，
回退场景下 SQL / EX / 错误码均来自实际采用轮次（首轮），**不默认取最后一次 attempt**。
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from sqlmate.agent.clarify.protocol import build_question, clarification_protocol_hash
from sqlmate.agent.clarify.loop import (
    ClarifyResult,
    ClarifyTurn,
    TERM_CLARIFIED,
    TERM_DEGRADED,
    TERM_NO_CLARIFY,
)
from sqlmate.agent.clarify.detect import DetectionResult
from sqlmate.evaluation.adjudication.attribution import Attribution
from sqlmate.evaluation.clarify import clarify_eval
from sqlmate.evaluation.clarify.clarify_eval import (
    clarify_block_meta,
    clarify_result_to_eval_item,
    clarify_run_meta,
)
from sqlmate.evaluation.clarify.clarify_oracle import intent_mapping_hash
from sqlmate.evaluation.clarify.user_simulator import (
    OUTCOME_MATCHED,
    UserSimulator,
)
from sqlmate.evaluation.dataset.dataset import Ambiguity, EvalSample
from sqlmate.execution.sandbox import SandboxResult


def _gold(rows: list[tuple] | None = None) -> SandboxResult:
    rows = rows if rows is not None else [(1,)]
    return SandboxResult(ok=True, columns=["n"], rows=rows, row_count=len(rows))


def _failed_gold(code: str = "gold_error") -> SandboxResult:
    return SandboxResult(ok=False, error_code=code, error_message="boom")


def _turn(
    turn_no: int,
    sql: str,
    ex: bool | None,
    *,
    execution_ok: bool = True,
    error_code: str | None = None,
    latency: float = 0.01,
    tokens: dict | None = None,
    asked_slot: str | None = None,
    options=(),
    answer: str | None = None,
) -> ClarifyTurn:
    return ClarifyTurn(
        turn=turn_no,
        asked_slot=asked_slot,
        options=tuple(options),
        answer=answer,
        sql=sql,
        execution_ok=execution_ok,
        ex=ex,
        error_code=error_code,
        latency_s=latency,
        tokens=tokens,
    )


def _result(
    turns: list[ClarifyTurn],
    final_turn: int,
    term: str,
    *,
    detection: DetectionResult | None = None,
) -> ClarifyResult:
    return ClarifyResult(
        question="q",
        turns=tuple(turns),
        final_turn=final_turn,
        detection=detection,
        business_semantics=True,
        max_turns=2,
        terminated_reason=term,
    )


def _sample(category: str = "clear") -> EvalSample:
    return EvalSample(id="x", question="q", gold_sql="SELECT 1", category=category)


def _fake_execute() -> object:
    def execute(sql: str) -> SandboxResult:
        if sql == "SELECT 1":
            return SandboxResult(ok=True, columns=["n"], rows=[(1,)], row_count=1)
        if sql == "SELECT 2":
            return SandboxResult(ok=True, columns=["n"], rows=[(2,)], row_count=1)
        return SandboxResult(ok=False, error_code="syntax_error", error_message="bad")

    return execute


def _patch_attribute(monkeypatch) -> list[str]:
    """替换归因，记录被归因的 SQL，隔离转换逻辑与归因内部实现。"""
    calls: list[str] = []

    def fake_attr(sample, pred_sql, *, pred_result=None, compare_reason="", execute=None):
        calls.append(pred_sql)
        return Attribution(
            label=f"attr:{pred_sql}",
            failure_type="semantic",
            source="rule",
            detail="",
            evidence={},
        )

    monkeypatch.setattr(clarify_eval, "attribute_semantic", fake_attr)
    return calls


# --- 不追问：final_turn=1，顶层即首轮 ------------------------------------------

def test_no_clarify_final_is_turn1(monkeypatch):
    _patch_attribute(monkeypatch)
    turn1 = _turn(1, "SELECT 1", ex=True)
    result = _result([turn1], final_turn=1, term=TERM_NO_CLARIFY)

    item = clarify_result_to_eval_item(_sample(), _gold(), result, execute=_fake_execute())

    assert item.predicted_sql == "SELECT 1"
    assert item.ex is True
    assert item.execution_ok is True
    assert item.error_code is None
    assert len(item.attempts) == 1
    assert item.attempts[0]["attempt"] == 1
    assert item.attempts[0]["ex"] is True
    assert item.attribution is None  # 首轮答对，无归因


# --- 澄清成功：final_turn=2，但首轮归因仍是失败分布来源 -------------------------

def test_clarified_final_is_turn2_but_attribution_is_turn1(monkeypatch):
    calls = _patch_attribute(monkeypatch)
    q = build_question("sales_amount")
    turn1 = _turn(1, "SELECT 2", ex=False)  # 首轮错
    turn2 = _turn(2, "SELECT 1", ex=True, asked_slot="sales_amount", options=q.options, answer="goods_only")
    result = _result([turn1, turn2], final_turn=2, term=TERM_CLARIFIED)

    item = clarify_result_to_eval_item(_sample("ambiguous"), _gold(), result, execute=_fake_execute())

    # 终态来自 turn2
    assert item.predicted_sql == "SELECT 1"
    assert item.ex is True
    assert item.failure_type is None
    # 但首轮归因（失败分布来源）固定取 turn1
    assert item.attribution is not None
    assert item.attribution.label == "attr:SELECT 2"
    # attempts 顺序与轮次一致
    assert [a["attempt"] for a in item.attempts] == [1, 2]
    assert item.attempts[0]["sql"] == "SELECT 2"
    assert item.attempts[0]["ex"] is False
    assert item.attempts[1]["sql"] == "SELECT 1"
    assert item.attempts[1]["ex"] is True
    # 归因只对首轮（ex=False）调用，turn2 答对不调用
    assert calls == ["SELECT 2"]


# --- 第二轮执行失败回退：final_turn=1，顶层字段全部来自首轮 ----------------------

def test_second_turn_execution_failure_falls_back_to_turn1(monkeypatch):
    _patch_attribute(monkeypatch)
    q = build_question("sales_amount")
    turn1 = _turn(1, "SELECT 2", ex=False)  # 首轮执行成功但语义错
    turn2 = _turn(2, "SELECT bad", ex=False, execution_ok=False, error_code="syntax_error",
                  asked_slot="sales_amount", options=q.options, answer="goods_only")
    result = _result([turn1, turn2], final_turn=1, term=TERM_DEGRADED)

    item = clarify_result_to_eval_item(_sample("ambiguous"), _gold(), result, execute=_fake_execute())

    # 终态回退到 turn1：SQL / EX / 错误码 / 失败类型均来自首轮，不来自最后一次 attempt
    assert item.predicted_sql == "SELECT 2"
    assert item.ex is False
    assert item.error_code is None  # turn1 执行成功，无错误码（turn2 的 syntax_error 不得混入）
    assert item.failure_type == "semantic"  # turn1 是语义失败
    assert item.execution_ok is True  # turn1 执行成功
    # 最后一次 attempt（turn2）记录在案，但不是终态
    assert len(item.attempts) == 2
    assert item.attempts[1]["attempt"] == 2
    assert item.attempts[1]["error_code"] == "syntax_error"
    assert item.attempts[1]["execution_ok"] is False
    assert item.attempts[1]["ex"] is False


# --- 第二轮生成异常回退 --------------------------------------------------------

def test_second_turn_generation_exception_falls_back_to_turn1(monkeypatch):
    _patch_attribute(monkeypatch)
    q = build_question("time_range")
    turn1 = _turn(1, "SELECT 2", ex=False)
    turn2 = _turn(2, "", ex=False, execution_ok=False, error_code="llm_error: RuntimeError",
                  asked_slot="time_range", options=q.options, answer="rolling_30d")
    result = _result([turn1, turn2], final_turn=1, term=TERM_DEGRADED)

    item = clarify_result_to_eval_item(_sample("ambiguous"), _gold(), result, execute=_fake_execute())

    assert item.predicted_sql == "SELECT 2"
    assert item.ex is False
    assert item.error_code is None  # 来自 turn1，不是 turn2 的 llm_error
    assert item.failure_type == "semantic"
    assert item.attempts[1]["error_code"] == "llm_error: RuntimeError"
    # attempt 的 attribution 字段记录生成异常归因（failure_type 存于 attribution 内）
    assert item.attempts[1]["attribution"]["label"] == "llm_error: RuntimeError"
    assert item.attempts[1]["attribution"]["failure_type"] == "generation"


# --- gold_error：gold 失败时所有轮 ex 判 False，终态标记 gold -------------------

def test_gold_error_marks_final_as_gold(monkeypatch):
    _patch_attribute(monkeypatch)
    turn1 = _turn(1, "SELECT 1", ex=None)  # gold 失败 → run_clarification 判 None
    turn2 = _turn(2, "SELECT 2", ex=None, asked_slot="sales_amount",
                  options=build_question("sales_amount").options, answer="goods_only")
    result = _result([turn1, turn2], final_turn=2, term=TERM_CLARIFIED)

    item = clarify_result_to_eval_item(_sample(), _failed_gold("missing_table"), result, execute=_fake_execute())

    assert item.ex is False
    assert item.failure_type == "gold"
    assert item.attempts[1]["attribution"]["detail"] == "boom"
    assert item.error_code == "gold_error: missing_table"
    assert item.attempts[0]["ex"] is False
    assert item.attempts[1]["ex"] is False


# --- 不变量：attempts 与 turns 同序，first_attempt 恒为 turn1 -------------------

@pytest.mark.parametrize(
    "turns,final_turn",
    [
        ([_turn(1, "SELECT 1", True)], 1),
        ([_turn(1, "SELECT 2", False), _turn(2, "SELECT 1", True)], 2),
        ([_turn(1, "SELECT 2", False),
          _turn(2, "SELECT bad", False, execution_ok=False, error_code="x")], 1),
    ],
)
def test_attempts_order_and_first_always_turn1(monkeypatch, turns, final_turn):
    _patch_attribute(monkeypatch)
    result = _result(turns, final_turn=final_turn, term=TERM_DEGRADED if final_turn == 1 and len(turns) > 1 else TERM_CLARIFIED)

    item = clarify_result_to_eval_item(_sample(), _gold(), result, execute=_fake_execute())

    assert [a["attempt"] for a in item.attempts] == [t.turn for t in turns]
    assert item.attempts[0]["attempt"] == 1
    # 顶层终态字段等于 final_turn 对应 attempt
    final_attempt = item.attempts[final_turn - 1]
    assert item.predicted_sql == final_attempt["sql"]
    assert item.ex == final_attempt["ex"]


# --- final 必须落在 turns 内，否则拒绝 -----------------------------------------

def test_final_turn_out_of_range_raises(monkeypatch):
    _patch_attribute(monkeypatch)
    turn1 = _turn(1, "SELECT 1", True)
    result = _result([turn1], final_turn=99, term=TERM_CLARIFIED)

    with pytest.raises(IndexError):
        clarify_result_to_eval_item(_sample(), _gold(), result, execute=_fake_execute())


def test_empty_turns_raises(monkeypatch):
    _patch_attribute(monkeypatch)
    result = _result([], final_turn=1, term=TERM_NO_CLARIFY)
    with pytest.raises(ValueError):
        clarify_result_to_eval_item(_sample(), _gold(), result, execute=_fake_execute())


# --- 单题入口：正确实例化模拟器并接入 run_clarification -------------------------

def test_evaluate_one_clarified_wires_simulator_and_converts(monkeypatch):
    captured: dict = {}

    def fake_run(question, *, answer_callback, gold_result=None, **kwargs):
        captured["answer_callback"] = answer_callback
        captured["gold_result"] = gold_result
        captured["kwargs"] = kwargs
        turn1 = _turn(1, "SELECT 2", False)
        return _result([turn1], final_turn=1, term=TERM_NO_CLARIFY)

    monkeypatch.setattr(clarify_eval, "run_clarification", fake_run)
    monkeypatch.setattr(clarify_eval, "execute_sql", lambda sql: _gold())
    _patch_attribute(monkeypatch)

    from sqlmate.evaluation.clarify.clarify_eval import evaluate_one_clarified

    sample = _sample("ambiguous")
    gold_cache: dict[str, SandboxResult] = {}
    item, clarify_result, simulator = evaluate_one_clarified(sample, gold_cache)

    # ClarifyResult 原样返回，供 4.3.3 落盘 clarify 块
    assert clarify_result.final_turn == 1
    # 模拟器被作为回调传入
    assert captured["answer_callback"] is simulator
    assert captured["kwargs"]["business_semantics"] is True
    assert captured["kwargs"]["max_turns"] == 2
    # 转换结果正确
    assert item.id == "x"
    assert item.predicted_sql == "SELECT 2"
    assert len(item.attempts) == 1
    # gold 走缓存
    assert sample.gold_sql in gold_cache


# ---------------------------------------------------------------------------
# 4.3.3 轨迹 / 运行级 clarify 元数据构造
# ---------------------------------------------------------------------------

def test_clarify_run_meta_disabled_is_all_none():
    meta = clarify_run_meta(False, 2)
    assert meta["enabled"] is False
    assert meta["max_turns"] is None
    for key in (
        "loop_version",
        "eval_version",
        "simulator_version",
        "protocol_version",
        "protocol_hash",
        "intent_mapping_version",
        "intent_mapping_hash",
    ):
        assert meta[key] is None, key


def test_clarify_run_meta_enabled_locks_versions_and_hashes():
    meta = clarify_run_meta(True, 2)
    assert meta["enabled"] is True
    assert meta["max_turns"] == 2
    assert meta["protocol_hash"] == clarification_protocol_hash()
    assert meta["intent_mapping_hash"] == intent_mapping_hash()
    assert meta["loop_version"] == "v2"
    assert meta["eval_version"] == "v2"
    assert meta["simulator_version"] == "v2"


def test_clarify_block_meta_records_detection_outcome_and_term():
    detection = DetectionResult(
        slot="sales_amount",
        divergent=True,
        reason="候选 SQL 语义分叉",
        calls=1,
        latency_s=0.12,
    )
    turns = [
        _turn(1, "SELECT 1", False),
        _turn(2, "SELECT 2", True, asked_slot="sales_amount"),
    ]
    result = _result(turns, final_turn=2, term=TERM_CLARIFIED, detection=detection)
    sample = replace(
        _sample("ambiguous"),
        ambiguity=Ambiguity(
            slot="sales_amount", user_intent="商品金额，不含运费",
            candidate_sqls=("SELECT 1", "SELECT 2"),
        ),
    )
    sim = UserSimulator(sample)
    answer = sim.respond(build_question("sales_amount"))
    assert answer.option_id == "goods_only"
    assert answer.outcome == OUTCOME_MATCHED

    block = clarify_block_meta(result, sim)

    assert block["detection"] == detection.to_dict()
    assert block["oracle_outcome"] == OUTCOME_MATCHED
    assert block["asked_slot"] == "sales_amount"
    assert block["terminated_reason"] == TERM_CLARIFIED
    assert block["max_turns"] == 2
    # final_turn 由 _to_record 统一写，此处不重复
    assert "final_turn" not in block


def test_clarify_block_meta_no_clarify_uses_none_outcome():
    turns = [_turn(1, "SELECT 1", True)]
    result = _result(turns, final_turn=1, term=TERM_NO_CLARIFY)
    sim = UserSimulator(_sample())  # 未被追问 → last_outcome 为 None

    block = clarify_block_meta(result, sim)

    assert block["detection"] is None
    assert block["oracle_outcome"] is None
    assert block["asked_slot"] is None
    assert block["terminated_reason"] == TERM_NO_CLARIFY


@pytest.mark.parametrize(("first_tokens", "second_tokens", "expected"), [
    (None, None, None),
    ({}, {}, None),
    ({"input_tokens": 7, "output_tokens": 2, "total_tokens": 9},
     {"input_tokens": 3, "output_tokens": 1, "total_tokens": 4},
     {"input_tokens": 10, "output_tokens": 3, "total_tokens": 13}),
    (None, {"input_tokens": 3},
     {"input_tokens": 3, "output_tokens": 0, "total_tokens": 0}),
])
def test_adapter_aggregates_observed_usage_only(monkeypatch, first_tokens, second_tokens, expected):
    _patch_attribute(monkeypatch)
    turns = [
        _turn(1, "SELECT 1", True, tokens=first_tokens, latency=0.12049),
        _turn(2, "SELECT 1", True, tokens=second_tokens, latency=0.34049),
    ]
    result = _result(turns, final_turn=2, term=TERM_CLARIFIED)
    item = clarify_result_to_eval_item(_sample(), _gold(), result, execute=_fake_execute())
    assert [attempt["tokens"] for attempt in item.attempts] == [first_tokens, second_tokens]
    assert item.tokens == expected
    assert item.latency_s == pytest.approx(0.46)


@pytest.mark.parametrize('rows,stale_ex,expected_ex', [([(1,)], False, True), ([(2,)], True, False)])
def test_adapter_scores_actual_execution_not_runtime_ex(monkeypatch, rows, stale_ex, expected_ex):
    _patch_attribute(monkeypatch)
    pred = SandboxResult(ok=True, columns=['n'], rows=rows, row_count=1)
    turn = replace(_turn(1, 'SELECT 1', stale_ex), execution=pred)
    result = _result([turn], final_turn=1, term=TERM_NO_CLARIFY)
    item = clarify_result_to_eval_item(
        _sample(), _gold(), result,
        execute=lambda sql: pytest.fail('already executed; do not execute again'),
    )
    assert item.ex is expected_ex
    assert item.attempts[0]['ex'] is expected_ex
    assert (item.failure_type == 'semantic') is (not expected_ex)


def test_failed_gold_metadata_and_latency_precision(monkeypatch):
    _patch_attribute(monkeypatch)
    turn = replace(_turn(1, 'SELECT 1', None, latency=0.12345), execution=_gold())
    item = clarify_result_to_eval_item(
        _sample(), _failed_gold(), _result([turn], 1, TERM_NO_CLARIFY), execute=_fake_execute(),
    )
    assert item.gold_row_count == 0
    assert item.gold_truncated is False
    assert item.latency_s == 0.123
    assert item.ex is False
    assert item.failure_type == 'gold'


@pytest.mark.parametrize('scope,expected_identity', [('global', None), ('customer', 'customer-123')])
def test_clarify_adapter_forwards_only_scoped_identity(monkeypatch, scope, expected_identity):
    captured = {}

    def run(question, **kwargs):
        captured.update(kwargs)
        return _result([replace(_turn(1, 'SELECT 1', None), execution=_gold())], 1, TERM_NO_CLARIFY)

    monkeypatch.setattr(clarify_eval, 'run_clarification', run)
    sample = replace(_sample(), scope=scope, customer_unique_id='customer-123')
    clarify_eval.evaluate_one_clarified(sample, {sample.gold_sql: _gold()})
    assert captured['customer_unique_id'] == expected_identity
    assert 'gold_result' not in captured
