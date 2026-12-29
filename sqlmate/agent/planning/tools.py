"""v2.2.1 的服务端工具边界。每题创建一个 PlanningTools 实例。"""

import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any, Literal

from sqlmate.execution import sandbox
from sqlmate.execution.schema import TABLES

TOOL_CONTRACT_VERSION = "1"
MAX_SAMPLE_ROWS = 10
MAX_SAMPLE_CHARS = 256
MAX_SHAPE_COLUMNS = 64
MAX_SQL_CHARS = 16_384

_TOOL_ARGS = {
    "schema": ({"table"}, set()),
    "sample_values": ({"table", "column"}, {"limit"}),
    "try_sql": ({"sql"}, set()),
    "inspect_shape": (set(), set()),
}
_TABLES = {table.name: table for table in TABLES}

ToolStatus = Literal[
    "ok", "empty", "invalid_call", "out_of_scope", "no_result",
    "rejected", "timeout", "database_error",
]


@dataclass(frozen=True)
class ToolResult:
    status: ToolStatus
    observation: dict[str, Any] | None = None
    error_code: str | None = None


def _failure(result: sandbox.SandboxResult) -> ToolResult:
    code = result.error_code
    if code == "timeout":
        return ToolResult("timeout", error_code=code)
    if code in {"empty_sql", "multiple_statements", "not_select", "table_not_allowed"}:
        return ToolResult("rejected", error_code=code)
    return ToolResult("database_error", error_code=code)


class PlanningTools:
    def __init__(
        self, *, statement_timeout_ms: int = sandbox.DEFAULT_TIMEOUT_MS,
        max_rows: int = sandbox.DEFAULT_MAX_ROWS, deadline: float | None = None,
    ):
        if (
            type(statement_timeout_ms) is not int
            or not 1 <= statement_timeout_ms <= sandbox.DEFAULT_TIMEOUT_MS
        ):
            raise ValueError("statement_timeout_ms outside planning tool bounds")
        if type(max_rows) is not int or not 1 <= max_rows <= sandbox.DEFAULT_MAX_ROWS:
            raise ValueError("max_rows outside planning tool bounds")
        self._statement_timeout_ms = statement_timeout_ms
        self._max_rows = max_rows
        self._deadline = deadline
        self._candidate_result: sandbox.SandboxResult | None = None

    @property
    def candidate_result(self) -> sandbox.SandboxResult | None:
        """最近一次成功候选，供服务端提交和渲染。"""
        return self._candidate_result

    def call(self, name: str, arguments: object) -> ToolResult:
        """校验模型提供的工具名和参数，仅返回有界观察值及结构化状态。"""
        if name not in _TOOL_ARGS:
            return ToolResult("invalid_call", error_code="unknown_tool")
        if not isinstance(arguments, Mapping):
            return ToolResult("invalid_call", error_code="invalid_arguments")
        required, optional = _TOOL_ARGS[name]
        if not required <= arguments.keys() <= required | optional:
            return ToolResult("invalid_call", error_code="invalid_arguments")

        if name == "inspect_shape":
            return self._inspect_shape()
        if name == "try_sql":
            self._candidate_result = None
            sql = arguments["sql"]
            if not isinstance(sql, str) or not 1 <= len(sql) <= MAX_SQL_CHARS or not sql.strip():
                return ToolResult("invalid_call", error_code="invalid_sql")
            result = self._execute(sql, self._max_rows)
            if not result.ok:
                return _failure(result)
            self._candidate_result = result
            return ToolResult("ok" if result.row_count else "empty", {
                "row_count": result.row_count, "truncated": result.truncated,
            })

        table_name = arguments["table"]
        if not isinstance(table_name, str):
            return ToolResult("invalid_call", error_code="invalid_table")
        table = _TABLES.get(table_name)
        if table is None or table.name not in sandbox.ALLOWED_TABLES:
            return ToolResult("out_of_scope", error_code="table_not_allowed")
        if name == "schema":
            return ToolResult("ok", asdict(table))

        column_name = arguments["column"]
        limit = arguments.get("limit", MAX_SAMPLE_ROWS)
        if not isinstance(column_name, str) or type(limit) is not int or not 1 <= limit <= MAX_SAMPLE_ROWS:
            return ToolResult("invalid_call", error_code="invalid_sample_arguments")
        column = next((column for column in table.columns if column.name == column_name), None)
        if column is None:
            return ToolResult("out_of_scope", error_code="column_not_allowed")
        # 用静态摘要里的标识符生成 SQL。数据库端裁剪文本，沙箱裁剪行数。
        result = self._execute(
            f'SELECT LEFT(CAST("{column.name}" AS TEXT), {MAX_SAMPLE_CHARS}) '
            f'FROM public."{table.name}"',
            limit,
        )
        if not result.ok:
            return _failure(result)
        return ToolResult("ok" if result.row_count else "empty", {
            "values": [row[0] for row in result.rows],
            "truncated": result.truncated,
        })

    def _execute(self, sql: str, max_rows: int) -> sandbox.SandboxResult:
        timeout = self._statement_timeout_ms
        deadline_args: dict[str, Any] = {}
        if self._deadline is not None:
            timeout = min(timeout, int((self._deadline - time.monotonic()) * 1000))
            if timeout <= 0:
                return sandbox.SandboxResult(ok=False, error_code="timeout")
            deadline_args["deadline"] = self._deadline
        return sandbox.execute_sql(
            sql, max_rows=max_rows, statement_timeout_ms=timeout, **deadline_args,
        )

    def _inspect_shape(self) -> ToolResult:
        result = self._candidate_result
        if result is None:
            return ToolResult("no_result")
        columns = [
            {
                "name": name,
                "type_oid": result.column_type_oids[index] if index < len(result.column_type_oids) else None,
                "null_count": sum(row[index] is None for row in result.rows),
            }
            for index, name in enumerate(result.columns[:MAX_SHAPE_COLUMNS])
        ]
        return ToolResult("ok" if result.row_count else "empty", {
            "columns": columns,
            "column_count": len(result.columns),
            "columns_truncated": len(result.columns) > MAX_SHAPE_COLUMNS,
            "row_count": result.row_count,
            "truncated": result.truncated,
        })
