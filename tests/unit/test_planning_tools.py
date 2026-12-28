from unittest.mock import MagicMock, Mock

import pytest

from sqlmate.agent.planning import tools as tools_module
from sqlmate.agent.planning.tools import MAX_SHAPE_COLUMNS, PlanningTools
from sqlmate.execution import sandbox


@pytest.mark.parametrize(("name", "args", "status"), [
    ("unknown", {}, "invalid_call"),
    ("schema", [], "invalid_call"),
    ("schema", {"table": "pg_catalog.pg_class"}, "out_of_scope"),
    ("schema", {"table": "orders", "dsn": "override"}, "invalid_call"),
    ("sample_values", {"table": "orders", "column": "missing"}, "out_of_scope"),
    ("sample_values", {"table": "orders", "column": "order_id", "limit": True}, "invalid_call"),
    ("sample_values", {"table": "orders", "column": "order_id", "limit": 11}, "invalid_call"),
    ("try_sql", {"sql": " "}, "invalid_call"),
    ("try_sql", {"sql": "a" * 16385}, "invalid_call"),
])
def test_invalid_calls_do_not_execute(monkeypatch, name, args, status):
    execute = Mock()
    monkeypatch.setattr(sandbox, "execute_sql", execute)
    assert PlanningTools().call(name, args).status == status
    execute.assert_not_called()


def test_schema_and_sample(monkeypatch):
    tools = PlanningTools(statement_timeout_ms=125)
    execute = Mock(return_value=sandbox.SandboxResult(
        ok=True, rows=[("SP",), (None,)], row_count=2, truncated=True,
    ))
    monkeypatch.setattr(sandbox, "execute_sql", execute)
    assert tools.call("schema", {"table": "customers"}).observation["columns"][0]["name"] == "customer_id"
    execute.assert_not_called()
    result = tools.call("sample_values", {
        "table": "customers", "column": "customer_state", "limit": 2,
    })
    assert result.observation == {"values": ["SP", None], "truncated": True}
    execute.assert_called_once_with(
        'SELECT LEFT(CAST("customer_state" AS TEXT), 256) FROM public."customers"',
        max_rows=2, statement_timeout_ms=125,
    )


def test_shape_uses_only_latest_candidate(monkeypatch):
    tools = PlanningTools()
    count = MAX_SHAPE_COLUMNS + 1
    execute = Mock(side_effect=[
        sandbox.SandboxResult(
            ok=True, columns=["code"] * count, column_type_oids=[25],
            rows=[(None,) * count], row_count=1, truncated=True,
        ),
        sandbox.SandboxResult(ok=True),
        sandbox.SandboxResult(ok=False, error_code="timeout", error_message="private"),
    ])
    monkeypatch.setattr(sandbox, "execute_sql", execute)
    assert tools.call("inspect_shape", {}).status == "no_result"
    assert tools.call("try_sql", {"sql": "SELECT NULL"}).status == "ok"
    execute.assert_called_once_with("SELECT NULL", max_rows=1000, statement_timeout_ms=5000)
    shape = tools.call("inspect_shape", {}).observation
    assert len(shape["columns"]) == MAX_SHAPE_COLUMNS
    assert shape["columns"][0] == {"name": "code", "type_oid": 25, "null_count": 1}
    assert shape["columns"][1]["type_oid"] is None
    assert shape["columns_truncated"] and shape["truncated"]
    assert shape["row_count"] == 1
    assert execute.call_count == 1
    assert tools.call("try_sql", {"sql": "SELECT 1 WHERE FALSE"}).status == "empty"
    assert tools.call("inspect_shape", {}).status == "empty"
    failed = tools.call("try_sql", {"sql": "SELECT 1"})
    assert (failed.status, failed.error_code, failed.observation) == ("timeout", "timeout", None)
    assert tools.call("inspect_shape", {}).status == "no_result"


def test_database_error_and_sandbox_rejection(monkeypatch):
    tools = PlanningTools()
    pool = Mock(side_effect=RuntimeError("private connection detail"))
    monkeypatch.setattr(sandbox, "get_pool", pool)
    denied = tools.call("try_sql", {"sql": "SELECT * FROM pg_catalog.pg_class"})
    assert (denied.status, denied.error_code) == ("rejected", "table_not_allowed")
    pool.assert_not_called()
    failed = tools.call("try_sql", {"sql": "SELECT 1"})
    assert (failed.status, failed.error_code, failed.observation) == (
        "database_error", "connection_error", None,
    )
    pool.assert_called_once()


def test_shape_reads_cursor_metadata_and_bounded_rows(monkeypatch):
    pool = MagicMock()
    connection = pool.connection.return_value.__enter__.return_value
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.description = [Mock(type_code=25)]
    cursor.description[0].name = "city"
    cursor.fetchall.return_value = [("sao paulo",)] * 999 + [(None,), (None,)]
    monkeypatch.setattr(sandbox, "get_pool", Mock(return_value=pool))

    tools = PlanningTools()
    tried = tools.call("try_sql", {"sql": "SELECT customer_city AS city FROM customers"})
    assert tried.observation == {"row_count": 1000, "truncated": True}
    shape = tools.call("inspect_shape", {}).observation
    assert shape["columns"] == [{"name": "city", "type_oid": 25, "null_count": 1}]
    assert cursor.execute.call_count == 2
    assert cursor.execute.call_args.args[0].endswith("LIMIT 1001")


def test_execute_allows_one_ms_remaining_budget(monkeypatch):
    """剩余 1ms 时仍派发查询，不得把 `timeout <= 0` 放宽到 `<= 1`。"""
    tools = PlanningTools(statement_timeout_ms=1, deadline=100.001)
    execute = Mock(return_value=sandbox.SandboxResult(ok=True, row_count=1))
    monkeypatch.setattr(sandbox, "execute_sql", execute)
    monkeypatch.setattr(tools_module.time, "monotonic", lambda: 100.0)

    assert tools.call("try_sql", {"sql": "SELECT 1"}).status == "ok"
    execute.assert_called_once_with(
        "SELECT 1", max_rows=1000, statement_timeout_ms=1, deadline=100.001,
    )
