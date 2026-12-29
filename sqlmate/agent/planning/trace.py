"""规划轨迹的落盘投影。模型上下文与工具原始值留在运行时。"""
from __future__ import annotations

import re
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from sqlmate.agent.planning.tools import MAX_SAMPLE_ROWS, ToolResult

from sqlmate.execution.sandbox import KNOWN_ERROR_CODES
from sqlmate.execution.schema import TABLES
from sqlmate.observability.logging import scrub

if TYPE_CHECKING:
    from sqlmate.agent.planning.loop import PlanOutcome, PlanningUsage
    from sqlmate.agent.planning_routes import ProbePlan

TRACE_VERSION = 1
_TOOLS = frozenset({"schema", "sample_values", "try_sql", "inspect_shape"})
_TABLE_COLUMNS = {table.name: {column.name for column in table.columns} for table in TABLES}
_ERROR_CODES = KNOWN_ERROR_CODES | {
    "unknown_tool", "invalid_arguments", "invalid_sql", "invalid_table",
    "invalid_sample_arguments", "column_not_allowed",
}
_KEY_LITERAL = re.compile(r"(?i)\b(?:sk-[a-z0-9_-]{8,}|gh[pousr]_[a-z0-9_]{8,})\b")


_DSN_USERINFO = re.compile(r"(?i)((?:postgresql|postgres)(?:\+\w+)?://)[^@\s/'\"]+@")
_QUOTED_CREDENTIAL = re.compile(
    r"""(?i)((?:api[_-]?key|password|passwd|secret|access[_-]?token|authorization)\s*(?:[=:]\s*|\s+))'((?:''|[^'])*)'"""
)


def trace_sql(sql: str) -> str:
    sql = _DSN_USERINFO.sub(r"\1***@", sql)
    sql = _QUOTED_CREDENTIAL.sub(r"\1'***'", sql)
    return _KEY_LITERAL.sub("***", scrub(sql))


def safe_tool_error(code: str | None) -> str | None:
    if code is None:
        return None
    return code if code in _ERROR_CODES else "tool_error"


def tool_entry(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """只保留静态白名单参数。候选 SQL 单独记录在实际试执行步骤。"""
    params = {}
    table = arguments.get("table")
    if name in {"schema", "sample_values"} and isinstance(table, str) and table in _TABLE_COLUMNS:
        params["table"] = table
        column = arguments.get("column")
        if name == "sample_values" and isinstance(column, str) and column in _TABLE_COLUMNS[table]:
            params["column"] = column
    if name == "sample_values":
        limit = arguments.get("limit")
        if type(limit) is int and 1 <= limit <= MAX_SAMPLE_ROWS:
            params["limit"] = limit
    return {"name": name if name in _TOOLS else "unknown", "arguments": params, "dispatched": False}


def tool_result(tool: dict[str, Any], result: ToolResult) -> None:
    observation = result.observation or {}
    summary = {
        key: observation[key] for key in ("row_count", "truncated", "column_count", "columns_truncated")
        if key in observation
    }
    if "values" in observation:
        summary["sample_count"] = len(observation["values"])
    if tool["name"] == "schema" and "columns" in observation:
        summary["column_count"] = len(observation["columns"])
    if tool["name"] == "inspect_shape" and "columns" in observation:
        summary["columns"] = [
            {"type_oid": column["type_oid"], "null_count": column["null_count"]}
            for column in observation["columns"]
        ]
    tool.update(status=result.status, summary=summary)
    if result.error_code:
        tool["error_code"] = safe_tool_error(result.error_code)


class PlanningTrace:
    def __init__(self) -> None:
        self.steps: list[dict[str, Any]] = []
        self.selected_steps: dict[str, int] = {}
        self.probe_plan: ProbePlan | None = None

    def finish(self, outcome: PlanOutcome, usage: PlanningUsage, *, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
        budget = usage.budget()
        budget["elapsed_s"] = round(usage.elapsed_s, 6)
        return {
            "version": TRACE_VERSION,
            "steps": self.steps,
            **({"probe_plan": asdict(self.probe_plan)} if self.probe_plan is not None else {}),
            **({"fallback": fallback} if fallback is not None else {}),
            "terminal": {
                "reason": outcome.reason,
                "selected_step": self.selected_steps.get(outcome.sql),
                "selection": (
                    "baseline_fallback" if fallback is not None and fallback["attempts"] else
                    "none" if outcome.execution is None else
                    "submitted" if outcome.reason == "submitted" else
                    "clarification_baseline" if outcome.slot is not None else "fallback"
                ),
                "clarification_slot": outcome.slot,
                "budget": budget,
            },
        }
