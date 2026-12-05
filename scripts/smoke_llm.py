"""LLM 冒烟测试：验证 .env 配置、chat 调用与 embedding 维度。

运行：
    PYTHONPATH=. uv run python scripts/smoke_llm.py
"""

from __future__ import annotations

import sys
import time

from sqlmate.llm import create_chat_model, create_embeddings
from sqlmate.settings import get_settings


def main() -> int:
    settings = get_settings()

    print(f"base_url : {settings.llm_base_url}")
    print(f"model    : {settings.llm_model}")
    print(f"api_key  : {'已配置' if settings.llm_api_key.get_secret_value() else '未配置'}")

    if not settings.llm_api_key.get_secret_value():
        print("跳过：LLM_API_KEY 为空")
        return 1

    started = time.perf_counter()
    model = create_chat_model(streaming=False, enable_thinking=False)
    message = model.invoke("用一句话说明 SQL 中 SELECT 和 WHERE 的作用。")
    elapsed = time.perf_counter() - started

    content = message.content
    if not isinstance(content, str):
        content = str(content)

    reasoning = message.additional_kwargs.get("reasoning_content")
    print(f"\nchat 调用成功，耗时 {elapsed:.2f}s")
    print(f"reasoning_content: {'有' if reasoning else '无'}")
    print(f"content: {content[:200]}")

    try:
        embeddings = create_embeddings()
        vector = embeddings.embed_query("orders table: order_id, customer_id")
        print(f"\nembedding 调用成功，维度 = {len(vector)}")
        if len(vector) != settings.embedding_dim:
            print(
                f"警告：EMBEDDING_DIM={settings.embedding_dim}，"
                f"实际返回 {len(vector)}，建 pgvector 表前必须对齐"
            )
    except Exception as exc:
        print(f"\nembedding 调用失败：{type(exc).__name__}: {exc}")
        return 2

    return 0


if __name__ == "__main__":
    sys.exit(main())
