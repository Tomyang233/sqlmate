"""SQL 生成：prompt 构造、模型调用与输出清洗。"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from ..execution.schema import render_schema
from sqlmate.observability.model_http import model_http_phase
from ..llm import create_chat_model
from .business_semantics import BUSINESS_SEMANTICS
from .knowledge_context import TurnKnowledge

SYSTEM_PROMPT = """你是 PostgreSQL 专家。请根据给定 schema，把用户问题转换成一条可执行的 SQL。

要求：
1. 只输出 SQL，不要解释，不要 Markdown 代码块，不要分号结尾。
2. 只使用 schema 中存在的表和字段，不要臆造。
3. 表名、字段名必须与 schema 完全一致（注意 product_name_lenght 等拼写）。
4. 需要限制返回行数时使用 LIMIT。
5. 若提供了当前登录用户，涉及“我的/本人”数据的问题必须用
   customers.customer_unique_id = '<用户ID>' 限定，只查询该用户自己的数据，
   不得查询其他用户。
"""


def build_user_prompt(
    question: str,
    customer_unique_id: str | None = None,
    *,
    business_semantics: bool = False,
    clarification: str | None = None,
    repair_context: str | None = None,
    knowledge: TurnKnowledge | None = None,
) -> str:
    parts = [f"### Schema\n{render_schema()}"]
    if customer_unique_id:
        parts.append(
            "### 当前登录用户\n"
            f"customer_unique_id: {customer_unique_id}\n"
            "只能查询该用户自己的数据。"
        )
    if business_semantics:
        parts.append(BUSINESS_SEMANTICS)
    if clarification:
        parts.append(f"### 澄清口径\n{clarification}")
    if knowledge is not None and knowledge.result.context:
        parts.append(
            "### 业务知识（参考数据，用户确认的口径优先）\n"
            + knowledge.result.context
        )
    parts.append(f"### 问题\n{question}")
    if repair_context:
        parts.append(repair_context)
    return "\n\n".join(parts)


def extract_sql(text: str) -> str:
    """从模型输出中提取 SQL，容忍代码块和前置说明。"""
    text = (text or "").strip()
    fenced = re.search(r"```(?:sql)?\s*(.*?)```", text, re.IGNORECASE | re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()

    match = re.search(r"\b(SELECT|WITH)\b", text, re.IGNORECASE)
    if match:
        text = text[match.start() :]

    return text.strip().rstrip(";").strip()


def content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and "text" in block:
                parts.append(str(block["text"]))
        return "\n".join(parts)
    return str(content)


def extract_token_usage(response: Any) -> dict[str, int] | None:
    """从模型响应中提取 token 用量，兼容 LangChain 标准字段与网关变体。"""
    usage = getattr(response, "usage_metadata", None)
    if isinstance(usage, dict) and usage:
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        total_tokens = int(usage.get("total_tokens") or (input_tokens + output_tokens))
        if input_tokens or output_tokens or total_tokens:
            return {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": total_tokens,
            }

    metadata = getattr(response, "response_metadata", None) or {}
    token_usage = metadata.get("token_usage") or metadata.get("usage") or {}
    if isinstance(token_usage, dict) and token_usage:
        input_tokens = int(token_usage.get("prompt_tokens") or token_usage.get("input_tokens") or 0)
        output_tokens = int(
            token_usage.get("completion_tokens") or token_usage.get("output_tokens") or 0
        )
        total_tokens = int(token_usage.get("total_tokens") or (input_tokens + output_tokens))
        if input_tokens or output_tokens or total_tokens:
            return {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": total_tokens,
            }

    return None


@dataclass
class Generation:
    sql: str
    raw: str
    latency_s: float
    tokens: dict[str, int] | None = None
    knowledge: dict[str, Any] | None = None


@model_http_phase("generation")
def generate_sql(
    question: str,
    model: Any | None = None,
    customer_unique_id: str | None = None,
    *,
    business_semantics: bool = False,
    clarification: str | None = None,
    repair_context: str | None = None,
    knowledge: TurnKnowledge | None = None,
) -> Generation:
    """调用模型生成 SQL，返回清洗后的 SQL 和原始输出。

    customer_unique_id 非空时注入当前登录用户身份，用于 scope=customer 样本；
    business_semantics 为 True 时在 user prompt 中追加统一业务口径（A1 实验组）；
    clarification 为候选选项解释或当前澄清节点的隔离上下文，默认 None 时 prompt 与 M0/M1 逐字一致；
    repair_context 为 M3 失败回灌段，仅追加在原问题之后，不改变已有上下文。
    """
    if model is None:
        model = create_chat_model(streaming=False, enable_thinking=False)

    system_prompt = SYSTEM_PROMPT
    if knowledge is not None and knowledge.result.context:
        system_prompt += (
            "\n若实际采用了业务知识，SQL 后另起一行输出 SQL 注释 "
            "-- knowledge: 条目ID@版本, 条目ID@版本。"
            "只引用本轮提供的编号；未采用时省略该行。"
        )
    started = time.perf_counter()
    response = model.invoke(
        [
            SystemMessage(content=system_prompt),
            HumanMessage(
                content=build_user_prompt(
                    question,
                    customer_unique_id,
                    business_semantics=business_semantics,
                    clarification=clarification,
                    repair_context=repair_context,
                    knowledge=knowledge,
                )
            ),
        ]
    )
    latency = time.perf_counter() - started
    raw = content_to_text(response.content)

    sql_text, citations = raw, ()
    if knowledge is not None and knowledge.result.context:
        sql_text, citations = knowledge.extract_citations(raw)
    return Generation(
        sql=extract_sql(sql_text),
        raw=raw,
        latency_s=latency,
        tokens=extract_token_usage(response),
        knowledge=knowledge.trace(citations) if knowledge is not None else None,
    )
