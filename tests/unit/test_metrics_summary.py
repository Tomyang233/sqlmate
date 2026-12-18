"""阶段 7.2 看板聚合：每日对账、窗口校验、聚合 SQL 与静态报告渲染。"""

from __future__ import annotations

from typing import Any

import pytest

from sqlmate.observability import summary as summary_module
from sqlmate.observability.summary import (
    MAX_WINDOW_DAYS,
    MetricsUnavailableError,
    _merge_daily,
    _window,
    build_summary,
)
from scripts.metrics_report import render_html

SUMMARY: dict[str, Any] = {
    "generated_at": "2026-12-17T00:00:00+00:00",
    "window_days": 7,
    "env": "test<&>",
    "requests": {
        "total": 12,
        "errors": 2,
        "error_rate": 0.1667,
        "p95_latency_ms": 320,
        "rate_limited": 1,
        "budget_blocked": 2,
        "llm_errors": 3,
    },
    "models": [
        {
            "model": "m<1>",
            "role": "sql",
            "input_tokens": 100,
            "output_tokens": 50,
            "total_tokens": 150,
            "est_cost": 0.001,
        }
    ],
    "daily": [
        {
            "day": "2026-12-16",
            "tokens": 100,
            "est_cost": 0.001,
            "budget_tokens": 120,
            "token_delta": -20,
        },
        {
            "day": "2026-12-17",
            "tokens": 50,
            "est_cost": 0.0,
            "budget_tokens": None,
            "token_delta": None,
        },
    ],
}


def test_merge_daily_adds_delta_and_keeps_budget_only_days() -> None:
    merged = _merge_daily(
        usage_days=[("2026-12-16", 100, 0.5), ("2026-12-17", 50, 0.0)],
        budget_days=[("2026-12-16", 120), ("2026-12-15", 80)],
    )
    assert [item["day"] for item in merged] == ["2026-12-15", "2026-12-16", "2026-12-17"]
    assert merged[0]["tokens"] == 0
    assert merged[0]["token_delta"] == -80
    assert merged[1]["token_delta"] == -20
    assert merged[2]["budget_tokens"] is None
    assert merged[2]["token_delta"] is None


def test_window_rejects_invalid_days() -> None:
    with pytest.raises(ValueError):
        _window(0)
    with pytest.raises(ValueError):
        _window(MAX_WINDOW_DAYS + 1)
    assert _window(7) == 7


def test_build_summary_wraps_unavailable_tables(monkeypatch) -> None:
    def boom(_dsn: str) -> Any:
        raise RuntimeError("conn refused")

    monkeypatch.setattr(summary_module, "get_pool", boom)
    with pytest.raises(MetricsUnavailableError):
        build_summary("postgresql://state", days=7)


class _FakeCursor:
    def __init__(self, results: list[Any]) -> None:
        self._results = list(results)
        self.log: list[tuple[str, tuple[Any, ...]]] = []

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.log.append((" ".join(sql.split()), params))

    def fetchone(self) -> Any:
        return self._results.pop(0)

    def fetchall(self) -> Any:
        return self._results.pop(0)


class _FakeConnection:
    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor

    def __enter__(self) -> "_FakeConnection":
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    def cursor(self) -> _FakeCursor:
        return self._cursor


class _FakePool:
    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor

    def connection(self) -> _FakeConnection:
        return _FakeConnection(self._cursor)


def test_build_summary_aggregates_requests_models_and_daily(monkeypatch) -> None:
    cursor = _FakeCursor(
        [
            (12, 2, 320.4, 1, 2, 3),
            [("fake-model", "sql", 100, 50, 150, 0.001)],
            [("2026-12-16", 100, 0.001)],
            [("2026-12-16", 120)],
        ]
    )
    monkeypatch.setattr(summary_module, "get_pool", lambda _dsn: _FakePool(cursor))

    payload = build_summary("postgresql://state", days=7, env="prod")

    assert payload["window_days"] == 7
    assert payload["env"] == "prod"
    assert payload["requests"] == {
        "total": 12,
        "errors": 2,
        "error_rate": 0.1667,
        "p95_latency_ms": 320,
        "rate_limited": 1,
        "budget_blocked": 2,
        "llm_errors": 3,
    }
    assert payload["models"] == [
        {
            "model": "fake-model",
            "role": "sql",
            "input_tokens": 100,
            "output_tokens": 50,
            "total_tokens": 150,
            "est_cost": 0.001,
        }
    ]
    assert payload["daily"][0]["token_delta"] == -20

    request_sql, request_params = cursor.log[0]
    assert "percentile_cont(0.95)" in request_sql
    assert "env = %s" in request_sql
    assert request_params == (7, "prod")
    # 预算计数按天从 rate_counters 读，键格式 budget:{ip}:{date}
    assert "split_part(key, ':', 3)" in cursor.log[3][0]
    assert "budget:%%" in cursor.log[3][0]


def test_render_html_renders_cards_tables_and_escapes_env() -> None:
    page = render_html(SUMMARY)
    assert "SQLMate 运行与成本看板" in page
    assert "320 ms" in page
    assert "16.67%" in page
    assert "fake-model" not in page
    assert "m&lt;1&gt;" in page
    assert "test&lt;&amp;&gt;" in page
    assert "-20" in page
    assert "—" in page


def test_render_html_marks_empty_tables() -> None:
    empty = {
        **SUMMARY,
        "models": [],
        "daily": [],
    }
    page = render_html(empty)
    assert 'colspan="6" class="empty"' in page
    assert 'colspan="5" class="empty"' in page
