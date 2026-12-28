"""Verify either v2.4.1 endpoint through SQLMate's chat model factory."""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4

from openai import APITimeoutError
from langchain_core.language_models.chat_models import BaseChatModel

from sqlmate.llm import create_chat_model
from sqlmate.settings import Settings

PROMPT = "请用一句话说明 SQL 中 SELECT 和 WHERE 的作用。"
LOCAL_MODEL = "Qwen2.5-Coder-7B-Instruct-Q4_K_M-LOT"


def probe(
    settings: Settings,
    *,
    model_id: str,
    expect_rejection: bool = False,
    prompt: str | list[tuple[str, str]] = PROMPT,
    model: BaseChatModel | None = None,
    stream_usage: bool = False,
) -> dict:
    result = {
        "request_id": uuid4().hex,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "case": "unknown_model" if expect_rejection else "normal",
        "requested_model": model_id,
        "response_model": None,
        "ttft_s": None,
        "finish_signal_s": None,
        "elapsed_s": None,
        "finish_reason": None,
        "input_tokens": None,
        "output_tokens": None,
    }
    started = None
    try:
        if model is None:
            model = create_chat_model(settings=settings, model=model_id, streaming=True, enable_thinking=False)
        started = perf_counter()
        options = {"stream_usage": True} if stream_usage else {}
        for chunk in model.stream(prompt, **options):
            elapsed = perf_counter() - started
            reasoning = chunk.additional_kwargs.get("reasoning_content")
            if result["ttft_s"] is None and (chunk.text or reasoning):
                result["ttft_s"] = elapsed
            if response_model := chunk.response_metadata.get("model_name"):
                result["response_model"] = response_model
            if finish_reason := chunk.response_metadata.get("finish_reason"):
                result["finish_reason"] = finish_reason
                result["finish_signal_s"] = elapsed
            if usage := chunk.usage_metadata:
                result["input_tokens"] = usage.get("input_tokens")
                result["output_tokens"] = usage.get("output_tokens")
        if expect_rejection:
            result["status"] = "unexpected_stream"  # The endpoint may route unknown IDs to a default.
        elif result["ttft_s"] is None or result["finish_signal_s"] is None:
            result["status"] = "incomplete_stream"
        else:
            result["status"] = "ok"
    except Exception as exc:
        status_code = getattr(exc, "status_code", None)
        result["http_status"] = status_code
        result["error_type"] = type(exc).__name__
        if expect_rejection and status_code in {400, 404, 422} and result["ttft_s"] is None:
            result["status"] = "expected_rejection"
        elif isinstance(exc, (APITimeoutError, TimeoutError)):
            result["status"] = "timeout"
        else:
            result["status"] = "error"
    if started is not None:
        result["elapsed_s"] = perf_counter() - started
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=("local", "gateway"))
    parser.add_argument("--gateway-model", help="Exact model ID advertised by the school gateway.")
    args = parser.parse_args()

    if args.arm == "local":
        model_id = LOCAL_MODEL
        base_url = "http://127.0.0.1:8014/v1"
        api_key = "local"
        thinking_style = "none"
    else:
        model_id = args.gateway_model or os.environ.get("LLM_MODEL")
        base_url = os.environ.get("LLM_BASE_URL")
        api_key = os.environ.get("LLM_API_KEY")
        thinking_style = "chat_template"
        if not all((model_id, base_url, api_key)):
            parser.error("gateway requires LLM_BASE_URL, LLM_API_KEY and --gateway-model or LLM_MODEL")

    settings = Settings(
        _env_file=None,
        llm_base_url=base_url,
        llm_api_key=api_key,
        llm_thinking_style=thinking_style,
        llm_temperature=0.0,
        llm_seed=42,
        llm_max_tokens=64,
        llm_max_retries=0,
        llm_timeout=60.0,
    )
    normal = probe(settings, model_id=model_id)
    requests = [normal]
    validation_passed = False
    if normal["status"] == "ok":
        negative = probe(settings, model_id=f"v2-4-unknown-{uuid4().hex}", expect_rejection=True)
        requests.append(negative)
        http_status = negative.get("http_status")
        # A gateway HTTP failure verifies error recording without identifying its cause.
        validation_passed = negative["status"] == "expected_rejection" or (
            args.arm == "gateway" and negative["status"] == "error"
            and negative["ttft_s"] is None
            and http_status is not None and 400 <= http_status <= 599
        )
    print(json.dumps({
        "stage": "v2-vllm",
        "arm": args.arm,
        "validation_passed": validation_passed,
        "host": urlsplit(base_url).hostname,
        "prompt": PROMPT,
        "seed": settings.llm_seed,
        "temperature": settings.llm_temperature,
        "max_tokens": settings.llm_max_tokens,
        "max_retries": settings.llm_max_retries,
        "timeout_s": settings.llm_timeout,
        "thinking_style": thinking_style,
        "requests": requests,
    }, ensure_ascii=False, indent=2))
    return 0 if validation_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
