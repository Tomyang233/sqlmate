from threading import Event
from unittest.mock import Mock

import pytest

from sqlmate import llm
from sqlmate.llm import build_extra_body
from sqlmate.settings import Settings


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


def test_call_model_before_rejects_request_at_exact_deadline(monkeypatch):
    """截止时间等于当前时刻时不派发模型请求（`>=` 而非 `>`）。"""
    calls = [0]

    def fake_monotonic():
        calls[0] += 1
        return 0.0 if calls[0] == 1 else 10.0

    monkeypatch.setattr(llm.time, "monotonic", fake_monotonic)
    dispatched = Event()

    def request():
        dispatched.set()
        return "late"

    with pytest.raises(llm.ModelDeadlineExceeded):
        llm.call_model_before(10.0, request)
    assert not dispatched.wait(0.2)


def test_create_chat_model_temperature_fallback_and_override(monkeypatch):
    """temperature 为 None 时回落到设置值，显式传值则覆盖；两分支都存在。"""
    init = Mock(return_value="model")
    monkeypatch.setattr(llm, "init_chat_model", init)
    monkeypatch.setattr(llm, "model_http_client", lambda *args, **kwargs: {})
    settings = Settings(_env_file=None, llm_api_key="test-key", llm_model="test-model", llm_temperature=0.3)

    assert llm.create_chat_model(settings=settings) == "model"
    assert init.call_args.kwargs["temperature"] == 0.3
    assert llm.create_chat_model(temperature=0.75, settings=settings) == "model"
    assert init.call_args.kwargs["temperature"] == 0.75
