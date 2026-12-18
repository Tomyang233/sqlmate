#!/usr/bin/env python3
"""生成成本与运行看板的静态 HTML（阶段 7.2）。

用法：
    uv run python scripts/metrics_report.py
    uv run python scripts/metrics_report.py --days 14 --out artifacts/reports/metrics.html
    uv run python scripts/metrics_report.py --env prod

数据来自 state 库的 ``web_request_metrics`` / ``web_llm_usage`` 与 ``rate_counters``，
只读聚合：不调模型、不重跑沙箱、不读取问题全文与结果行。默认写入
``artifacts/reports/metrics_report.html``，可直接作为静态产物托管。
"""

from __future__ import annotations

import sys
from pathlib import Path

# 脚本直跑时 sys.path[0] 是 scripts/，需把项目根加入才能 import sqlmate
# （与仓库内其他脚本一致，无需额外设置 PYTHONPATH）。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import html
from typing import Any

from sqlmate.observability.summary import MetricsUnavailableError, build_summary
from sqlmate.settings import get_settings

DEFAULT_OUT = Path("artifacts/reports/metrics_report.html")


def render_html(summary: dict[str, Any]) -> str:
    requests = summary["requests"]
    rows = "".join(
        "<tr>"
        f"<td>{html.escape(str(item['model']))}</td>"
        f"<td>{html.escape(str(item['role']))}</td>"
        f"<td>{item['input_tokens']:,}</td>"
        f"<td>{item['output_tokens']:,}</td>"
        f"<td>{item['total_tokens']:,}</td>"
        f"<td>{item['est_cost']:.6f}</td>"
        "</tr>"
        for item in summary["models"]
    )
    daily_rows = "".join(
        "<tr>"
        f"<td>{html.escape(str(item['day']))}</td>"
        f"<td>{item['tokens']:,}</td>"
        f"<td>{item['est_cost']:.6f}</td>"
        f"<td>{'—' if item['budget_tokens'] is None else format(item['budget_tokens'], ',')}</td>"
        f"<td>{'—' if item['token_delta'] is None else format(item['token_delta'], ',')}</td>"
        "</tr>"
        for item in summary["daily"]
    )
    if not rows:
        rows = '<tr><td colspan="6" class="empty">窗口内没有模型调用</td></tr>'
    if not daily_rows:
        daily_rows = '<tr><td colspan="5" class="empty">窗口内没有用量数据</td></tr>'

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>SQLMate 运行与成本看板</title>
<style>
  :root {{ color-scheme: light; }}
  body {{ margin: 0; padding: 32px; font-family: -apple-system, "Segoe UI", sans-serif;
         color: #1f2933; background: #f7f9fb; }}
  h1 {{ font-size: 22px; margin: 0 0 4px; }}
  .meta {{ color: #52606d; font-size: 13px; margin-bottom: 24px; }}
  .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
            gap: 12px; margin-bottom: 28px; }}
  .card {{ background: #fff; border: 1px solid #e4e7eb; border-radius: 10px; padding: 14px 16px; }}
  .card .label {{ font-size: 12px; color: #7b8794; }}
  .card .value {{ font-size: 24px; font-weight: 600; margin-top: 4px; }}
  table {{ width: 100%; border-collapse: collapse; background: #fff; margin-bottom: 28px;
           border: 1px solid #e4e7eb; border-radius: 10px; overflow: hidden; }}
  th, td {{ padding: 9px 12px; text-align: left; font-size: 13px; border-bottom: 1px solid #eef2f6; }}
  th {{ background: #f0f4f8; color: #52606d; font-weight: 600; }}
  td.empty {{ color: #9aa5b1; text-align: center; }}
  h2 {{ font-size: 16px; margin: 0 0 10px; }}
  .note {{ font-size: 12px; color: #7b8794; line-height: 1.6; }}
</style>
</head>
<body>
<h1>SQLMate 运行与成本看板</h1>
<p class="meta">时间窗 {summary["window_days"]} 天 · environment {html.escape(str(summary["env"] or "all"))}
 · 生成于 {html.escape(summary["generated_at"])}</p>

<div class="cards">
  <div class="card"><div class="label">请求量</div><div class="value">{requests["total"]:,}</div></div>
  <div class="card"><div class="label">P95 延迟</div><div class="value">{requests["p95_latency_ms"]:,} ms</div></div>
  <div class="card"><div class="label">错误率</div><div class="value">{requests["error_rate"]:.2%}</div></div>
  <div class="card"><div class="label">限流拦截</div><div class="value">{requests["rate_limited"]:,}</div></div>
  <div class="card"><div class="label">预算拦截</div><div class="value">{requests["budget_blocked"]:,}</div></div>
  <div class="card"><div class="label">llm_error</div><div class="value">{requests["llm_errors"]:,}</div></div>
</div>

<h2>分模型 token 与估算成本</h2>
<table>
  <thead><tr><th>模型</th><th>角色</th><th>输入 token</th><th>输出 token</th>
  <th>总 token</th><th>估算成本</th></tr></thead>
  <tbody>{rows}</tbody>
</table>

<h2>每日用量与预算计数对账</h2>
<table>
  <thead><tr><th>日期 (UTC)</th><th>指标 token</th><th>估算成本</th>
  <th>预算计数 token</th><th>差额</th></tr></thead>
  <tbody>{daily_rows}</tbody>
</table>

<p class="note">口径：指标 token 来自本轮模型调用累计，预算计数来自限流存储的每日累计；
预算计数保留 3 天，超出窗口的历史日期只显示指标值。两者差额用于发现重复计费或漏记，
不改变预算判定逻辑。</p>
</body>
</html>
"""


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="生成 SQLMate 成本与运行看板")
    parser.add_argument("--days", type=int, default=7, help="时间窗天数（默认 7）")
    parser.add_argument("--env", default=None, help="只统计指定 environment")
    parser.add_argument("--dsn", default=settings.web_state_dsn, help="状态库 DSN")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="输出 HTML 路径")
    args = parser.parse_args(argv)

    if not args.dsn:
        print("WEB_STATE_DSN 未配置，无法读取指标表", file=sys.stderr)
        return 2
    try:
        summary = build_summary(args.dsn, days=args.days, env=args.env)
    except (MetricsUnavailableError, ValueError) as exc:
        print(f"指标聚合失败：{exc}", file=sys.stderr)
        return 2

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_html(summary), encoding="utf-8")
    print(f"看板已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
