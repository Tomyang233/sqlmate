"""M2 盲检测：槽位解析、候选生成、执行失败降级与分歧判定。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from sqlmate.agent.clarify import detect as detect_module
from sqlmate.agent.clarify.detect import (
    CLASSIFIER_SYSTEM_PROMPT,
    build_classifier_prompt,
    detect_ambiguity,
    parse_slot_decision,
)
from sqlmate.execution.sandbox import SandboxResult


class ClassifierModel:
    def __init__(self, content: str, usage_metadata: dict | None = None):
        self.content = content
        self.usage_metadata = usage_metadata

    def invoke(self, messages):
        self.messages = messages
        return SimpleNamespace(
            content=self.content,
            usage_metadata=self.usage_metadata,
            response_metadata={},
        )


class SequenceClassifier:
    """按调用顺序返回不同分类结果，用于验证显式槽位后的一次重试。"""

    def __init__(self, contents: list[str], usage_metadata: dict | None = None):
        self.contents = contents
        self.usage_metadata = usage_metadata
        self.calls = 0

    def invoke(self, messages):
        content = self.contents[min(self.calls, len(self.contents) - 1)]
        self.calls += 1
        return SimpleNamespace(
            content=content,
            usage_metadata=self.usage_metadata,
            response_metadata={},
        )


class SqlModel:
    """按澄清解释返回不同 SQL，用于模拟逐选项候选生成。"""

    def __init__(self, rules, usage_metadata: dict | None = None):
        self.rules = rules
        self.usage_metadata = usage_metadata
        self.prompts: list[str] = []

    def invoke(self, messages):
        prompt = messages[-1].content
        self.prompts.append(prompt)
        for marker, sql in self.rules:
            if marker in prompt:
                return SimpleNamespace(
                    content=sql,
                    usage_metadata=self.usage_metadata,
                    response_metadata={},
                )
        raise AssertionError(f"没有匹配的候选规则: {prompt[-200:]}")


def _result(rows, columns=("n",)) -> SandboxResult:
    return SandboxResult(
        ok=True,
        columns=list(columns),
        rows=list(rows),
        row_count=len(rows),
    )


def _failed(code: str = "syntax_error") -> SandboxResult:
    return SandboxResult(ok=False, error_code=code, error_message="boom")


def test_parse_slot_decision_accepts_frozen_slots_and_fenced_json():
    slot, reason = parse_slot_decision('{"slot": "sales_amount"}')
    assert (slot, reason) == ("sales_amount", "slot_detected")

    slot, reason = parse_slot_decision('```json\n{"slot": "null_policy"}\n```')
    assert (slot, reason) == ("null_policy", "slot_detected")


def test_parse_slot_decision_abstain_and_invalid_output():
    assert parse_slot_decision('{"slot": "abstain"}') == (None, "classifier_abstain")
    assert parse_slot_decision('{"slot": "customer_grain"}') == (
        None,
        "classifier_invalid_slot",
    )
    assert parse_slot_decision("我觉得没有歧义") == (None, "classifier_unparseable")


def test_classifier_prompt_lists_only_frozen_slots():
    prompt = build_classifier_prompt("最近一个月销售额是多少？")
    for slot in ("time_range", "sales_amount", "amount_basis", "sales_volume"):
        assert slot in CLASSIFIER_SYSTEM_PROMPT
    assert "customer_grain" not in CLASSIFIER_SYSTEM_PROMPT
    assert "最近一个月销售额是多少？" in prompt


def test_detects_divergence_between_option_candidates(monkeypatch):
    classifier = ClassifierModel('{"slot": "time_range"}')
    sql_model = SqlModel(
        [
            ("从锚点向前 30 天计算", "SELECT 'rolling'"),
            ("按自然月或日历月边界计算", "SELECT 'calendar'"),
        ]
    )
    monkeypatch.setattr(
        detect_module,
        "execute_sql",
        lambda sql: _result([(1,)]) if "rolling" in sql else _result([(2,)]),
    )

    result = detect_ambiguity("最近一个月卖了多少？", classifier=classifier, sql_model=sql_model)

    assert result.slot == "time_range"
    assert result.divergent is True
    assert result.should_clarify is True
    assert result.reason == "divergent"
    assert [candidate.option_id for candidate in result.candidates] == [
        "rolling_30d",
        "calendar_month",
    ]
    assert len(result.divergent_pairs) == 1
    assert (result.divergent_pairs[0].left, result.divergent_pairs[0].right) == (
        "rolling_30d",
        "calendar_month",
    )
    assert result.calls == 3


def test_all_candidates_equal_means_no_clarification(monkeypatch):
    classifier = ClassifierModel('{"slot": "sales_amount"}')
    sql_model = SqlModel(
        [
            ("不含运费", "SELECT 1"),
            ("freight_value", "SELECT 1"),
        ]
    )
    monkeypatch.setattr(detect_module, "execute_sql", lambda sql: _result([(1,)]))

    result = detect_ambiguity("销售总额是多少？", classifier=classifier, sql_model=sql_model)

    assert result.slot == "sales_amount"
    assert result.divergent is False
    assert result.divergent_pairs == ()
    assert result.reason == "all_equal"


def test_abstain_skips_candidate_generation():
    classifier = ClassifierModel('{"slot": "abstain"}')
    sql_model = SqlModel([])

    result = detect_ambiguity("一共有多少个订单？", classifier=classifier, sql_model=sql_model)

    assert result.slot is None
    assert result.candidates == ()
    assert result.divergent is False
    assert result.reason == "classifier_abstain"
    assert result.calls == 1
    assert sql_model.prompts == []


def test_invalid_classifier_output_degrades_to_no_clarification():
    classifier = ClassifierModel("not json")
    result = detect_ambiguity("一共有多少个订单？", classifier=classifier, sql_model=SqlModel([]))
    assert result.slot is None
    assert result.divergent is False
    assert result.reason == "classifier_unparseable"


def test_explicit_wording_vetoes_classifier_slot():
    # 问题已明确“商品件数”，即使分类器误判也不生成候选
    classifier = ClassifierModel('{"slot": "sales_volume"}')
    sql_model = SqlModel([])

    result = detect_ambiguity(
        "商品件数最多的 5 个品类是哪些？", classifier=classifier, sql_model=sql_model
    )

    assert result.slot is None
    assert result.reason == "explicitly_resolved"
    assert result.candidates == ()
    assert sql_model.prompts == []


def test_unsupported_slot_is_vetoed():
    # 问题没有“平均 / 每单”等线索，分类器却给出 aggregation_grain，视为误判
    classifier = ClassifierModel('{"slot": "aggregation_grain"}')
    result = detect_ambiguity(
        "商品件数最多的 5 个品类是哪些？", classifier=classifier, sql_model=SqlModel([])
    )
    assert result.slot is None
    assert result.reason == "unsupported_slot"


def test_relative_time_without_explicit_window_is_not_vetoed(monkeypatch):
    classifier = ClassifierModel('{"slot": "time_range"}')
    sql_model = SqlModel([("从锚点向前 30 天", "SELECT 1"), ("按自然月", "SELECT 2")])
    monkeypatch.setattr(
        detect_module,
        "execute_sql",
        lambda sql: _result([(1,)]) if sql.endswith("1") else _result([(2,)]),
    )

    result = detect_ambiguity(
        "最近一个月的订单数是多少？", classifier=classifier, sql_model=sql_model
    )

    assert result.slot == "time_range"
    assert result.reason == "divergent"


def test_candidate_execution_failure_degrades_to_no_clarification(monkeypatch):
    classifier = ClassifierModel('{"slot": "amount_basis"}')
    sql_model = SqlModel(
        [
            ("商品明细口径", "SELECT price"),
            ("实际支付口径", "SELECT payment"),
        ]
    )
    monkeypatch.setattr(
        detect_module,
        "execute_sql",
        lambda sql: _failed() if "payment" in sql else _result([(1,)]),
    )

    result = detect_ambiguity("销售额是多少？", classifier=classifier, sql_model=sql_model)

    assert result.slot == "amount_basis"
    assert result.divergent is False
    assert result.reason == "candidate_execution_failed"
    assert len(result.candidates) == 2


def test_classifier_error_degrades_to_no_clarification():
    class BrokenClassifier:
        def invoke(self, messages):
            raise RuntimeError("gateway down")

    result = detect_ambiguity(
        "一共有多少个订单？", classifier=BrokenClassifier(), sql_model=SqlModel([])
    )
    assert result.slot is None
    assert result.reason.startswith("classifier_error")
    assert result.calls == 1


def test_tokens_are_aggregated_across_calls(monkeypatch):
    usage = {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}
    classifier = ClassifierModel('{"slot": "sales_amount"}', usage_metadata=usage)
    sql_model = SqlModel(
        [
            ("不含运费", "SELECT 1"),
            ("freight_value", "SELECT 2"),
        ],
        usage_metadata=usage,
    )
    monkeypatch.setattr(
        detect_module,
        "execute_sql",
        lambda sql: _result([(1,)]) if sql.endswith("1") else _result([(2,)]),
    )

    result = detect_ambiguity("销售总额是多少？", classifier=classifier, sql_model=sql_model)

    assert result.calls == 3
    assert result.tokens == {"input_tokens": 30, "output_tokens": 6, "total_tokens": 36}
    payload = result.to_dict()
    assert payload["slot"] == "sales_amount"
    assert payload["divergent"] is True
    assert payload["tokens"]["total_tokens"] == 36


def test_candidate_prompt_injects_only_interpretation(monkeypatch):
    classifier = ClassifierModel('{"slot": "sales_amount"}')
    sql_model = SqlModel(
        [
            ("不含运费", "SELECT 1"),
            ("freight_value", "SELECT 2"),
        ]
    )
    monkeypatch.setattr(
        detect_module,
        "execute_sql",
        lambda sql: _result([(1,)]) if sql.endswith("1") else _result([(2,)]),
    )

    detect_ambiguity("销售总额是多少？", classifier=classifier, sql_model=sql_model)

    assert len(sql_model.prompts) == 2
    for prompt in sql_model.prompts:
        assert "### 澄清口径" in prompt
        assert "### 问题\n销售总额是多少？" in prompt
        # 候选 SQL 不会反向进入提示词
        assert "SELECT" not in prompt


def test_detection_is_deterministic_for_same_input(monkeypatch):
    classifier = ClassifierModel('{"slot": "sales_amount"}')
    rules = [("不含运费", "SELECT 1"), ("freight_value", "SELECT 2")]
    monkeypatch.setattr(
        detect_module,
        "execute_sql",
        lambda sql: _result([(1,)]) if sql.endswith("1") else _result([(2,)]),
    )

    first = detect_ambiguity(
        "销售总额是多少？", classifier=classifier, sql_model=SqlModel(rules)
    )
    second = detect_ambiguity(
        "销售总额是多少？", classifier=classifier, sql_model=SqlModel(rules)
    )

    assert first.slot == second.slot == "sales_amount"
    assert [c.sql for c in first.candidates] == ["SELECT 1", "SELECT 2"]
    assert [c.sql for c in first.candidates] == [c.sql for c in second.candidates]
    assert first.divergent is second.divergent is True


def test_abstention_latency_uses_elapsed_time(monkeypatch):
    ticks = iter([10.0, 10.1, 10.3, 10.5])
    monkeypatch.setattr(detect_module.time, "perf_counter", lambda: next(ticks))
    result = detect_ambiguity("订单数？", classifier=ClassifierModel('{"slot":"abstain"}'))
    assert result.latency_s == 0.5
    assert result.calls == 1
    assert result.tokens == {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}


def test_partial_token_usage_does_not_invent_missing_counts(monkeypatch):
    # 模型明确报告总量但不报告输入/输出时，缺失字段仍应为零。
    model = ClassifierModel('{"slot":"abstain"}', usage_metadata={"total_tokens": 5})
    result = detect_ambiguity("订单数？", classifier=model)
    assert result.tokens == {"input_tokens": 0, "output_tokens": 0, "total_tokens": 5}


def test_detection_without_usage_has_zero_independent_counters():
    first = detect_module.DetectionResult(slot=None)
    second = detect_module.DetectionResult(slot=None)
    assert first.to_dict()["tokens"] == {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    first.tokens["input_tokens"] = 99
    assert second.tokens["input_tokens"] == 0


def test_malformed_json_is_classified_as_unparseable():
    assert parse_slot_decision('{"slot": }') == (None, "classifier_unparseable")


def test_default_classifier_uses_frozen_fast_model_options(monkeypatch):
    captured = {}

    def factory(**kwargs):
        captured.update(kwargs)
        return ClassifierModel('{"slot":"abstain"}')

    monkeypatch.setattr(detect_module, "create_chat_model", factory)
    result = detect_ambiguity("订单数？")
    assert captured == {"role": "fast", "streaming": False, "enable_thinking": False, "temperature": 0.0}
    assert result.should_clarify is False
    assert result.reason == "classifier_abstain"


def test_candidate_generation_failure_preserves_partial_trace(monkeypatch):
    class FailsOnSecondCandidate:
        def __init__(self):
            self.calls = 0

        def invoke(self, messages):
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("gateway down")
            return SimpleNamespace(content="SELECT 1", usage_metadata=None, response_metadata={})

    executed = []

    def execute(sql):
        executed.append(sql)
        return _result([(1,)])

    model = FailsOnSecondCandidate()
    monkeypatch.setattr(detect_module, "execute_sql", execute)
    result = detect_ambiguity(
        "销售总额是多少？", classifier=ClassifierModel('{"slot":"sales_amount"}'), sql_model=model,
    )
    assert result.reason == "candidate_generation_failed: RuntimeError"
    assert result.should_clarify is False
    assert result.calls == 3
    assert model.calls == 2
    assert executed == ["SELECT 1"]
    assert [candidate.sql for candidate in result.candidates] == ["SELECT 1"]


def test_explicit_slot_retries_and_accepts_another_unresolved_slot(monkeypatch):
    # 「每笔订单」已明确聚合粒度，分类器首选 aggregation_grain 应被否决；
    # 二次分类改选 amount_basis（金额口径仍未明确）时应接受并继续候选检测。
    classifier = SequenceClassifier(
        ['{"slot": "aggregation_grain"}', '{"slot": "amount_basis"}']
    )
    sql_model = SqlModel(
        [
            ("按商品明细口径统计", "SELECT 1"),
            ("按实际支付口径统计", "SELECT 2"),
        ]
    )
    monkeypatch.setattr(
        detect_module,
        "execute_sql",
        lambda sql: _result([(1,)]) if sql.endswith("1") else _result([(2,)]),
    )

    result = detect_ambiguity(
        "我平均每笔订单的金额是多少？只算有商品明细的订单。",
        classifier=classifier,
        sql_model=sql_model,
    )

    assert classifier.calls == 2
    assert result.slot == "amount_basis"
    assert result.reason == "divergent"
    assert result.calls == 4
    assert result.divergent is True


def test_retry_returning_same_explicit_slot_is_still_vetoed():
    classifier = SequenceClassifier(
        ['{"slot": "aggregation_grain"}', '{"slot": "aggregation_grain"}']
    )
    result = detect_ambiguity(
        "我平均每笔订单的金额是多少？",
        classifier=classifier,
        sql_model=SqlModel([]),
    )

    assert classifier.calls == 2
    assert result.slot is None
    assert result.reason == "explicitly_resolved"
    assert result.calls == 2
    assert result.candidates == ()


def test_retry_returning_another_explicit_slot_is_vetoed():
    classifier = SequenceClassifier(
        ['{"slot": "aggregation_grain"}', '{"slot": "amount_basis"}']
    )
    result = detect_ambiguity(
        "我平均每笔订单的支付金额是多少？",
        classifier=classifier,
        sql_model=SqlModel([]),
    )

    assert classifier.calls == 2
    assert result.slot is None
    assert result.reason == "explicitly_resolved"
    assert result.candidates == ()


def test_candidate_prompt_carries_aggregation_grain_guidance(monkeypatch):
    classifier = ClassifierModel('{"slot": "aggregation_grain"}')
    sql_model = SqlModel(
        [
            ("直接在明细粒度", "SELECT 1"),
            ("先按订单聚合每单指标", "SELECT 2"),
        ]
    )
    monkeypatch.setattr(
        detect_module,
        "execute_sql",
        lambda sql: _result([(1,)]) if sql.endswith("1") else _result([(2,)]),
    )

    detect_ambiguity(
        "所有评价的平均评分是多少？", classifier=classifier, sql_model=sql_model
    )

    assert len(sql_model.prompts) == 2
    assert "直接在明细行上聚合" in sql_model.prompts[0]
    assert "不要先按 order_id 汇总" in sql_model.prompts[0]
    assert "必须用 CTE 或子查询先按 order_id 汇总" in sql_model.prompts[1]


def test_candidate_prompt_carries_calendar_month_guidance(monkeypatch):
    classifier = ClassifierModel('{"slot": "time_range"}')
    sql_model = SqlModel(
        [
            ("从锚点向前 30 天计算", "SELECT 1"),
            ("按自然月或日历月边界计算", "SELECT 2"),
        ]
    )
    monkeypatch.setattr(
        detect_module,
        "execute_sql",
        lambda sql: _result([(1,)]) if sql.endswith("1") else _result([(2,)]),
    )

    detect_ambiguity("最近一个月的订单数是多少？", classifier=classifier, sql_model=sql_model)

    assert len(sql_model.prompts) == 2
    assert "interval '30 days'" in sql_model.prompts[0]
    assert "date_trunc('month'" not in sql_model.prompts[0]
    assert "date_trunc('month'" in sql_model.prompts[1]
    assert "interval '30 days'" not in sql_model.prompts[1]



def test_non_null_wording_vetoes_null_policy_slot():
    # clear 题显式写「均非空」时不允许再追问 NULL 口径
    classifier = ClassifierModel('{"slot": "null_policy"}')
    result = detect_ambiguity(
        "仅统计英文名称和重量均非空的商品。", classifier=classifier, sql_model=SqlModel([])
    )

    assert result.slot is None
    assert result.reason == "explicitly_resolved"
    assert result.candidates == ()


def test_transaction_amount_wording_supports_amount_basis(monkeypatch):
    # 「交易金额」应作为 amount_basis 线索，而不是被 cue 校验否决
    classifier = ClassifierModel('{"slot": "amount_basis"}')
    sql_model = SqlModel(
        [
            ("按商品明细口径统计", "SELECT 1"),
            ("按实际支付口径统计", "SELECT 2"),
        ]
    )
    monkeypatch.setattr(
        detect_module,
        "execute_sql",
        lambda sql: _result([(1,)]) if sql.endswith("1") else _result([(2,)]),
    )

    result = detect_ambiguity(
        "把我每笔订单的交易金额列出来，附上订单编号。",
        classifier=classifier,
        sql_model=sql_model,
    )

    assert result.slot == "amount_basis"
    assert result.divergent is True


def test_classifier_latency_is_elapsed_not_sum(monkeypatch):
    """分类器耗时是两次计时之差，不能把两个时刻相加。"""
    ticks = iter([100.0, 101.5, 102.0, 103.0])
    monkeypatch.setattr(detect_module.time, "perf_counter", lambda: next(ticks))

    result = detect_ambiguity("订单数？", classifier=ClassifierModel('{"slot": "abstain"}'))

    assert result.classifier_latency_s == pytest.approx(0.5)
