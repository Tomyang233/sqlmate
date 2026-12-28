"""模型工厂：所有聊天/向量模型统一从这里创建。"""

from __future__ import annotations

import time
from concurrent.futures import Future, wait
from contextvars import copy_context
from threading import Thread
from typing import Any, Callable, Literal, TypeVar

from langchain.chat_models import init_chat_model
from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_openai import OpenAIEmbeddings

from .model_pacing import model_request_deadline
from .observability.model_http import model_http_client
from .settings import Settings, get_settings

Role = Literal["sql", "fast"]
ResponseT = TypeVar("ResponseT")


class ModelDeadlineExceeded(TimeoutError):
    pass


def call_model_before(deadline: float, request: Callable[[], ResponseT]) -> ResponseT:
    """等待同步模型调用至截止时间，丢弃迟到响应。"""
    reply: Future[ResponseT] = Future()

    def invoke() -> None:
        try:
            if time.monotonic() >= deadline:
                raise ModelDeadlineExceeded
            with model_request_deadline(deadline):
                reply.set_result(request())
        except BaseException as exc:
            reply.set_exception(exc)

    if time.monotonic() >= deadline:
        raise ModelDeadlineExceeded
    Thread(target=copy_context().run, args=(invoke,), daemon=True).start()
    done, _ = wait([reply], timeout=max(0, deadline - time.monotonic()))
    if not done or time.monotonic() >= deadline:
        raise ModelDeadlineExceeded
    return reply.result()


def build_extra_body(
    thinking_style: str,
    enable_thinking: bool,
    max_tokens: int | None = None,
) -> dict[str, Any] | None:
    """按平台生成供应商扩展字段。

    chat_template：vLLM/SGLang，实测唯一稳定的 thinking 开关方式
    dashscope：阿里云百炼，顶层 enable_thinking
    none：不发送该字段
    """
    body: dict[str, Any] = {}

    if thinking_style == "chat_template":
        body["chat_template_kwargs"] = {"enable_thinking": enable_thinking}
    elif thinking_style == "dashscope":
        body["enable_thinking"] = enable_thinking

    # 学校网关文档使用 max_tokens；ChatOpenAI 1.x 默认发 max_completion_tokens，
    # 这里通过 extra_body 保持与网关文档一致。
    if max_tokens is not None:
        body["max_tokens"] = max_tokens

    return body or None


def create_chat_model(
    *,
    role: Role = "sql",
    streaming: bool = True,
    enable_thinking: bool = False,
    temperature: float | None = None,
    model: str | None = None,
    settings: Settings | None = None,
) -> BaseChatModel:
    s = settings or get_settings()

    api_key = s.llm_api_key.get_secret_value()
    if not api_key:
        raise ValueError("LLM_API_KEY 未配置，请检查 .env")

    return init_chat_model(
        model=model or s.model_for(role),
        model_provider="openai",
        base_url=s.llm_base_url,
        api_key=api_key,
        streaming=streaming,
        temperature=s.llm_temperature if temperature is None else temperature,
        max_retries=s.llm_max_retries,
        timeout=s.llm_timeout,
        seed=s.llm_seed,
        extra_body=build_extra_body(
            s.llm_thinking_style,
            enable_thinking,
            s.llm_max_tokens,
        ),
        **model_http_client(s.llm_base_url, s.llm_timeout, rpm=s.llm_http_rpm),
    )


def create_embeddings(settings: Settings | None = None) -> Embeddings:
    s = settings or get_settings()
    if not s.embedding_model:
        raise ValueError("EMBEDDING_MODEL 未配置，请检查 .env")

    api_key = s.resolve_embedding_api_key()
    if not api_key.get_secret_value():
        raise ValueError("EMBEDDING_API_KEY 与 LLM_API_KEY 均为空")

    return OpenAIEmbeddings(
        model=s.embedding_model,
        base_url=s.embedding_base_url or s.llm_base_url,
        api_key=api_key,
        timeout=s.llm_timeout,
        max_retries=s.llm_max_retries,
        # 非 OpenAI 网关通常不接受 token id 数组，直接发文本
        check_embedding_ctx_length=False,
    )
