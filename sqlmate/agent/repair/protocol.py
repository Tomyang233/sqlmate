"""M3 自修复协议的冻结常量与首轮失败回灌。"""
from __future__ import annotations

import hashlib
from typing import Any

from sqlmate.execution.sandbox import SandboxResult
from sqlmate.agent.generate import Generation, generate_sql
from sqlmate.agent.knowledge_context import TurnKnowledge

REPAIR_LOOP_VERSION = "v2"
MAX_REPAIRS = 2

REPAIR_PROMPT = """### SQL 执行错误修复
此前 SQL 未通过沙箱执行。根据失败 SQL、error_code 和 error_message 修复执行错误。
保持原问题的业务口径、输出列、聚合粒度、过滤、排序和 LIMIT 不变，不做额外优化。
只输出一条修复后的 PostgreSQL SELECT；不要解释、Markdown 代码块或结尾分号。"""


def is_sandbox_execution_failure(pred: SandboxResult | None) -> bool:
    """只有首次沙箱执行失败触发修复；生成 / gold / 语义失败没有可用回灌错误。"""
    return pred is not None and not pred.ok


def build_repair_context(
    failed_sql: str,
    error_code: str | None,
    error_message: str | None,
) -> str:
    """构造只包含失败 SQL 与结构化错误的修复回灌段，不注入 gold 或归因。"""
    return "\n".join(
        [
            REPAIR_PROMPT,
            "### 失败 SQL",
            failed_sql.strip(),
            "### 沙箱错误",
            f"error_code: {error_code or ''}",
            f"error_message: {(error_message or '').strip()}",
        ]
    )


def repair_sql(
    question: str,
    model: Any | None = None,
    customer_unique_id: str | None = None,
    *,
    business_semantics: bool = False,
    failed_sql: str,
    error_code: str | None,
    error_message: str | None,
    knowledge: TurnKnowledge | None = None,
    clarification: str | None = None,
) -> Generation:
    """复用原生成上下文生成修复 SQL；只追加失败 SQL 与结构化错误。"""
    optional_kwargs: dict[str, Any] = {"knowledge": knowledge} if knowledge is not None else {}
    if clarification is not None:
        optional_kwargs["clarification"] = clarification
    return generate_sql(
        question,
        model,
        customer_unique_id,
        business_semantics=business_semantics,
        repair_context=build_repair_context(failed_sql, error_code, error_message),
        **optional_kwargs,
    )


def repair_prompt_hash(text: str | None = None) -> str:
    """返回修复提示词的 sha256；默认对冻结正文逐字计算。"""
    payload = REPAIR_PROMPT if text is None else text
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
