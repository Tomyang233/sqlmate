from sqlmate.llm import build_extra_body


def test_chat_template_style():
    body = build_extra_body("chat_template", False)
    assert body == {"chat_template_kwargs": {"enable_thinking": False}}


def test_dashscope_style():
    body = build_extra_body("dashscope", True)
    assert body == {"enable_thinking": True}


def test_none_style_returns_none():
    assert build_extra_body("none", False) is None


def test_max_tokens_merged_into_extra_body():
    body = build_extra_body("chat_template", False, max_tokens=512)
    assert body == {
        "chat_template_kwargs": {"enable_thinking": False},
        "max_tokens": 512,
    }
