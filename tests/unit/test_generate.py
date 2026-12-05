from types import SimpleNamespace

from sqlmate.agent.generate import extract_token_usage, generate_sql


class FakeModel:
    def __init__(self, content, usage_metadata=None, response_metadata=None):
        self.content = content
        self.usage_metadata = usage_metadata
        self.response_metadata = response_metadata or {}

    def invoke(self, messages):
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
    assert generation.tokens == {
        "input_tokens": 100,
        "output_tokens": 20,
        "total_tokens": 120,
    }
