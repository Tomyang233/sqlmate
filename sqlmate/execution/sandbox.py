"""只读 SQL 沙箱。

所有 SQL（包括评测用的 gold SQL）都从这里执行，保证：
1. 只允许单条 SELECT，DDL/DML 直接拒绝；
2. 只允许访问 9 张白名单表；
3. 结果强制截断到 max_rows 行；
4. statement_timeout 生效；
5. 错误统一转换为结构化错误码，便于自修复模块消费。
"""

from __future__ import annotations

import os
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, TypedDict, cast

import psycopg
import sqlglot
from psycopg_pool import PoolTimeout
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError
from typing_extensions import LiteralString

from sqlmate.execution.pool import get_pool
from sqlmate.settings import get_settings

DEFAULT_MAX_ROWS = 1000
DEFAULT_TIMEOUT_MS = 5000

ALLOWED_TABLES = {
    "customers",
    "orders",
    "order_items",
    "order_payments",
    "order_reviews",
    "products",
    "sellers",
    "geolocation",
    "product_category_translation",
}

# 允许的顶层语句类型：SELECT 以及 UNION/INTERSECT/EXCEPT
_SELECT_TYPES = (exp.Select, exp.Union, exp.Intersect, exp.Except)

# PostgreSQL SQLSTATE -> 结构化错误码
_SQLSTATE_MAP = {
    "42601": "syntax_error",
    "42P01": "table_not_found",
    "42703": "column_not_found",
    "42702": "ambiguous_column",
    "42804": "type_mismatch",
    "42883": "undefined_function",
    "42803": "grouping_error",
    "42501": "permission_denied",
    "25006": "read_only_violation",
    "57014": "timeout",
    "22P02": "invalid_input",
    "22007": "invalid_datetime",
    "22008": "invalid_datetime",
    "21000": "cardinality_violation",
}

# 沙箱可能返回的全部错误码：数据库 SQLSTATE 映射 + 本地校验失败
KNOWN_ERROR_CODES = frozenset(_SQLSTATE_MAP.values()) | {
    "empty_sql",
    "multiple_statements",
    "not_select",
    "table_not_allowed",
    "execution_error",
    "connection_error",
}


@dataclass
class SandboxResult:
    ok: bool
    columns: list[str] = field(default_factory=list)
    rows: list[tuple[Any, ...]] = field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    elapsed_ms: float = 0.0
    error_code: str | None = None
    error_message: str | None = None

    column_type_oids: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """返回可直接序列化的结构（行转 list）。"""
        return {
            "ok": self.ok,
            "columns": self.columns,
            "rows": [list(r) for r in self.rows],
            "row_count": self.row_count,
            "truncated": self.truncated,
            "elapsed_ms": round(self.elapsed_ms, 3),
            "error_code": self.error_code,
            "error_message": self.error_message,
        }


def _error(code: str, message: str, elapsed_ms: float = 0.0) -> SandboxResult:
    return SandboxResult(
        ok=False,
        error_code=code,
        error_message=message,
        elapsed_ms=elapsed_ms,
    )


def _parse_single_statement(sql: str) -> exp.Expr | None:
    """解析 SQL，返回唯一的顶层语句；失败时抛 ValueError（带错误码）。"""
    statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    if not statements:
        raise ValueError("empty_sql")
    if len(statements) > 1:
        raise ValueError("multiple_statements")
    statement = statements[0]
    if not isinstance(statement, _SELECT_TYPES):
        raise ValueError("not_select")
    return statement


def _extract_tables(statement: exp.Expr) -> set[str]:
    """提取真实表名，排除 CTE 别名。"""
    cte_names = {cte.alias_or_name.lower() for cte in statement.find_all(exp.CTE)}
    tables = {table.name.lower() for table in statement.find_all(exp.Table)}
    return {t for t in tables if t and t not in cte_names}


def _build_executable_sql(statement: exp.Expr, max_rows: int) -> str:
    """把任意 SELECT 包一层子查询，强制不超过 max_rows+1 行。"""
    inner = statement.sql(dialect="postgres")
    return f"SELECT * FROM ({inner}) AS __sandbox_subquery LIMIT {max_rows + 1}"


class ExecKwargs(TypedDict, total=False):
    """execute_sql 的可选覆盖参数；仅传非 None 项，None 时保留沙箱默认。"""

    statement_timeout_ms: int
    max_rows: int


def execute_sql(
    sql: str,
    dsn: str | None = None,
    max_rows: int = DEFAULT_MAX_ROWS,
    statement_timeout_ms: int = DEFAULT_TIMEOUT_MS,
    *,
    deadline: float | None = None,
    params: Mapping[str, Any] | None = None,
) -> SandboxResult:
    """在只读沙箱中执行一条 SQL。"""
    sql = (sql or "").strip()
    if not sql:
        return _error("empty_sql", "SQL 不能为空")

    try:
        statement = _parse_single_statement(sql)
    except ValueError as exc:
        code = str(exc)
        messages = {
            "empty_sql": "SQL 不能为空",
            "multiple_statements": "只允许执行单条 SQL",
            "not_select": "只允许执行 SELECT 查询",
        }
        return _error(code, messages.get(code, code))
    except (ParseError, TokenError) as exc:
        return _error("syntax_error", str(exc))

    assert statement is not None
    tables = _extract_tables(statement)
    illegal = tables - ALLOWED_TABLES
    if illegal:
        return _error(
            "table_not_allowed",
            f"表不在白名单内: {', '.join(sorted(illegal))}",
        )

    executable_sql = _build_executable_sql(statement, max_rows)
    dsn = dsn or os.getenv("SQLMATE_DSN") or get_settings().sqlmate_dsn

    started = time.perf_counter()
    try:
        pool = get_pool(dsn)
        acquire: dict[str, float] = {}
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return _error("timeout", "执行预算已耗尽")
            acquire["timeout"] = min(pool.timeout, remaining)
        with pool.connection(**acquire) as conn:
            if deadline is not None:
                statement_timeout_ms = min(statement_timeout_ms, int((deadline - time.monotonic()) * 1000))
                if statement_timeout_ms <= 0:
                    return _error("timeout", "执行预算已耗尽")
            with conn.cursor() as cur:
                # 语句超时逐次设置，避免池里连接复用后残留上一次的取值
                cur.execute(
                    "SELECT set_config('statement_timeout', %s, false)",
                    (str(statement_timeout_ms),),
                )
                # SQL 由内部解析与白名单校验后拼接，不是外部输入
                if params is None:
                    cur.execute(cast(LiteralString, executable_sql))
                else:
                    cur.execute(cast(LiteralString, executable_sql), params)
                description = cur.description or ()
                columns = [desc.name for desc in description]
                column_type_oids = [desc.type_code for desc in description]
                fetched = cur.fetchall()
    except PoolTimeout as exc:
        elapsed = (time.perf_counter() - started) * 1000
        if deadline is not None and time.monotonic() >= deadline:
            return _error("timeout", "执行预算已耗尽", elapsed)
        return _error("connection_error", f"连接池等待超时: {exc}", elapsed)
    except psycopg.Error as exc:
        elapsed = (time.perf_counter() - started) * 1000
        code = _SQLSTATE_MAP.get(exc.sqlstate or "", "execution_error")
        return _error(code, str(exc).strip(), elapsed)
    except Exception as exc:  # 连接失败等非 SQL 错误
        elapsed = (time.perf_counter() - started) * 1000
        return _error("connection_error", str(exc), elapsed)

    elapsed = (time.perf_counter() - started) * 1000
    truncated = len(fetched) > max_rows
    rows = fetched[:max_rows]
    return SandboxResult(
        ok=True,
        columns=columns,
        column_type_oids=column_type_oids,
        rows=rows,
        row_count=len(rows),
        truncated=truncated,
        elapsed_ms=elapsed,
    )
