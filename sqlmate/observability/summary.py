"""运行与成本看板聚合（阶段 7.2）。

只读 state 库的两张指标表，按时间窗聚合：请求量、P95 延迟、限流 / 预算拦截、
``llm_error``、分模型 token 与估算成本，并与 ``rate_counters`` 的每日预算计数对账。
不调模型、不重跑沙箱；指标表不存在时抛 :class:`MetricsUnavailableError`，由调用方
转成结构化错误。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlmate.execution.pool import get_pool

MAX_WINDOW_DAYS = 90


class MetricsUnavailableError(RuntimeError):
    """指标表不可用（未建表 / state 库不可达）。"""


def _window(days: int) -> int:
    if days < 1:
        raise ValueError("days 必须 >= 1")
    if days > MAX_WINDOW_DAYS:
        raise ValueError(f"days 不能超过 {MAX_WINDOW_DAYS}")
    return days


def build_summary(
    dsn: str, *, days: int = 7, env: str | None = None
) -> dict[str, Any]:
    """聚合最近 ``days`` 天的请求与成本指标。"""
    window = _window(days)
    filter_sql = "AND env = %s" if env else ""
    filter_params: tuple[Any, ...] = (env,) if env else ()
    try:
        with get_pool(dsn).connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT count(*), "
                    " count(*) FILTER (WHERE status >= 400), "
                    " COALESCE(percentile_cont(0.95) WITHIN GROUP "
                    "   (ORDER BY latency_ms), 0), "
                    " count(*) FILTER (WHERE rate_limited), "
                    " count(*) FILTER (WHERE budget_blocked), "
                    " count(*) FILTER (WHERE error_code = 'llm_error') "
                    "FROM web_request_metrics "
                    "WHERE ts >= now() - make_interval(days => %s) "
                    f"{filter_sql}",
                    (window, *filter_params),
                )
                request_row = cur.fetchone() or (0, 0, 0, 0, 0, 0)

                cur.execute(
                    "SELECT model, role, "
                    " COALESCE(sum(input_tokens), 0), "
                    " COALESCE(sum(output_tokens), 0), "
                    " COALESCE(sum(total_tokens), 0), "
                    " COALESCE(sum(est_cost), 0) "
                    "FROM web_llm_usage "
                    "WHERE ts >= now() - make_interval(days => %s) "
                    f"{filter_sql} "
                    "GROUP BY model, role ORDER BY 6 DESC",
                    (window, *filter_params),
                )
                model_rows = cur.fetchall()

                cur.execute(
                    "SELECT (ts AT TIME ZONE 'UTC')::date AS day, "
                    " COALESCE(sum(total_tokens), 0), COALESCE(sum(est_cost), 0) "
                    "FROM web_llm_usage "
                    "WHERE ts >= now() - make_interval(days => %s) "
                    f"{filter_sql} "
                    "GROUP BY 1 ORDER BY 1",
                    (window, *filter_params),
                )
                usage_days = cur.fetchall()

                cur.execute(
                    "SELECT split_part(key, ':', 3) AS day, COALESCE(sum(value), 0) "
                    "FROM rate_counters "
                    "WHERE key LIKE 'budget:%%' AND expires_at > now() "
                    "GROUP BY 1 ORDER BY 1"
                )
                budget_days = cur.fetchall()
    except Exception as exc:  # noqa: BLE001 - 统一转成可识别的不可用错误
        raise MetricsUnavailableError("指标表不可用") from exc

    total, errors, p95, rate_limited, budget_blocked, llm_errors = request_row
    daily = _merge_daily(usage_days, budget_days)
    return {
        "generated_at": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
        "window_days": window,
        "env": env,
        "requests": {
            "total": int(total),
            "errors": int(errors),
            "error_rate": round(int(errors) / int(total), 4) if int(total) else 0.0,
            "p95_latency_ms": int(round(float(p95))),
            "rate_limited": int(rate_limited),
            "budget_blocked": int(budget_blocked),
            "llm_errors": int(llm_errors),
        },
        "models": [
            {
                "model": str(model),
                "role": str(role),
                "input_tokens": int(input_tokens),
                "output_tokens": int(output_tokens),
                "total_tokens": int(total_tokens),
                "est_cost": float(est_cost),
            }
            for model, role, input_tokens, output_tokens, total_tokens, est_cost in model_rows
        ],
        "daily": daily,
    }


def _merge_daily(
    usage_days: list[tuple[Any, ...]], budget_days: list[tuple[Any, ...]]
) -> list[dict[str, Any]]:
    """按天合并 token 用量与预算计数，给出对账差额。"""
    usage = {str(day): (int(tokens), float(cost)) for day, tokens, cost in usage_days}
    budget = {str(day): int(tokens) for day, tokens in budget_days}
    merged: list[dict[str, Any]] = []
    for day in sorted(set(usage) | set(budget)):
        tokens, cost = usage.get(day, (0, 0.0))
        budget_tokens = budget.get(day)
        merged.append(
            {
                "day": day,
                "tokens": tokens,
                "est_cost": cost,
                "budget_tokens": budget_tokens,
                "token_delta": tokens - budget_tokens if budget_tokens is not None else None,
            }
        )
    return merged
