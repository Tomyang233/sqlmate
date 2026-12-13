from types import SimpleNamespace

from sqlmate.agent import generate as generate_module
from sqlmate.agent.business_semantics import BUSINESS_SEMANTICS
from sqlmate.agent.generate import build_user_prompt, extract_token_usage, generate_sql
from sqlmate.execution.schema import render_schema


class FakeModel:
    def __init__(self, content, usage_metadata=None, response_metadata=None):
        self.content = content
        self.usage_metadata = usage_metadata
        self.response_metadata = response_metadata or {}
        self.messages = []

    def invoke(self, messages):
        self.messages = messages
        return SimpleNamespace(
            content=self.content,
            usage_metadata=self.usage_metadata,
            response_metadata=self.response_metadata,
        )


def test_extract_usage_metadata():
    response = SimpleNamespace(
        usage_metadata={"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}
    )
    assert extract_token_usage(response) == {
        "input_tokens": 10,
        "output_tokens": 2,
        "total_tokens": 12,
    }


def test_extract_falls_back_to_response_metadata():
    response = SimpleNamespace(
        usage_metadata=None,
        response_metadata={"token_usage": {"prompt_tokens": 8, "completion_tokens": 4}},
    )
    assert extract_token_usage(response) == {
        "input_tokens": 8,
        "output_tokens": 4,
        "total_tokens": 12,
    }


def test_extract_returns_none_without_usage():
    assert extract_token_usage(SimpleNamespace()) is None


def test_generate_sql_captures_tokens():
    model = FakeModel(
        "```sql\nSELECT count(*) FROM orders;\n```",
        usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
    )
    generation = generate_sql("一共有多少个订单？", model=model)
    assert generation.sql == "SELECT count(*) FROM orders"
    assert BUSINESS_SEMANTICS not in model.messages[-1].content
    assert generation.tokens == {
        "input_tokens": 100,
        "output_tokens": 20,
        "total_tokens": 120,
    }


def test_build_user_prompt_injects_customer_identity():
    prompt = build_user_prompt("我的订单有多少？", "abc123")

    assert "### 当前登录用户" in prompt
    assert "customer_unique_id: abc123" in prompt


def test_build_user_prompt_omits_identity_by_default():
    prompt = build_user_prompt("一共有多少个订单？")

    assert "### 当前登录用户" not in prompt


def test_generate_sql_forwards_identity_to_prompt():
    model = FakeModel("SELECT 1")

    generate_sql("我的订单有多少？", model=model, customer_unique_id="abc123")

    assert "customer_unique_id: abc123" in model.messages[-1].content


def test_build_user_prompt_without_business_semantics_is_verbatim_m0():
    question = "一共有多少个订单？"

    prompt = build_user_prompt(question)

    assert prompt == f"### Schema\n{render_schema()}\n\n### 问题\n{question}"
    assert "### 业务口径" not in prompt


def test_build_user_prompt_injects_business_semantics():
    question = "一共有多少个订单？"

    prompt = build_user_prompt(question, business_semantics=True)

    assert BUSINESS_SEMANTICS in prompt
    assert prompt.replace(BUSINESS_SEMANTICS + "\n\n", "", 1) == build_user_prompt(question)
    assert prompt.index("### Schema") < prompt.index("### 业务口径") < prompt.index("### 问题")


def test_generate_sql_forwards_business_semantics():
    model = FakeModel("SELECT 1")

    generate_sql("一共有多少个订单？", model=model, business_semantics=True)

    assert BUSINESS_SEMANTICS in model.messages[-1].content


def test_build_user_prompt_without_clarification_is_verbatim_default():
    question = "一共有多少个订单？"

    assert build_user_prompt(question, clarification=None) == build_user_prompt(question)


def test_build_user_prompt_injects_single_clarification_interpretation():
    question = "最近一个月销售额是多少？"
    interpretation = "金额只累计 order_items.price，不含运费"

    prompt = build_user_prompt(question, clarification=interpretation)

    assert "### 澄清口径" in prompt
    assert interpretation in prompt
    assert prompt.index("### Schema") < prompt.index("### 澄清口径") < prompt.index("### 问题")


def test_generate_sql_forwards_clarification():
    model = FakeModel("SELECT 1")

    generate_sql("最近一个月销售额是多少？", model=model, clarification="按滚动 30 天")

    assert "### 澄清口径\n按滚动 30 天" in model.messages[-1].content


def test_build_user_prompt_appends_repair_context_after_question():
    question = "一共有多少个订单？"
    repair_context = "### SQL 执行错误修复\n修复 SQL"

    prompt = build_user_prompt(question, repair_context=repair_context)

    assert prompt.index(f"### 问题\n{question}") < prompt.index(repair_context)
    assert prompt.startswith(build_user_prompt(question))


def test_generate_sql_forwards_repair_context():
    model = FakeModel("SELECT 1")

    generate_sql("一共有多少个订单？", model=model, repair_context="修复失败 SQL")

    assert "修复失败 SQL" in model.messages[-1].content


def test_generate_sql_uses_frozen_generation_options(monkeypatch):
    captured: dict = {}

    def fake_create(**kwargs):
        captured.update(kwargs)
        return FakeModel("SELECT 1")

    monkeypatch.setattr(generate_module, "create_chat_model", fake_create)

    generation = generate_sql("一共有多少个订单？")

    assert captured == {"streaming": False, "enable_thinking": False}
    assert 0 <= generation.latency_s < 5
