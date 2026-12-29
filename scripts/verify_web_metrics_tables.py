#!/usr/bin/env python3
"""验证真实部署卷上的两张指标表可写（阶段 7.2 收尾项）。

用法：
    uv run python scripts/verify_web_metrics_tables.py
    uv run python scripts/verify_web_metrics_tables.py --container sqlmate-pg --out artifacts/reports/web-metrics-verify.json
    uv run python scripts/verify_web_metrics_tables.py --keep-rows

流程（全部幂等，默认清理测试行）：
    1. 检查 public.web_request_metrics / public.web_llm_usage 是否存在；
       缺失时用 db/init/06_web_metrics.sql 在已有卷上补齐（不删卷、不动业务数据）。
    2. 校验 olist_state 对两表的 SELECT/INSERT 授权与无 UPDATE/DELETE 权限。
    3. 以 olist_state 身份写入一条带唯一 request_id 的请求指标与模型用量指标，
       并确认该账号无法 UPDATE/DELETE 指标行。
    4. 读回逐字段比对，并复现 build_summary 的核心聚合确认测试行被统计到。
    5. 用管理员账号删除测试行（olist_state 无 DELETE 权限），确认卷保持干净。

脚本通过 docker exec 操作目标 PostgreSQL 容器，不需要把数据库口令写到命令行或报告。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INIT_SQL = ROOT / "db" / "init" / "06_web_metrics.sql"


class VerifyError(RuntimeError):
    pass


def psql(
    container: str,
    user: str,
    db: str,
    sql: str | None = None,
    *,
    stdin_sql: str | None = None,
) -> str:
    cmd = [
        "docker", "exec", "-i", container,
        "psql", "-U", user, "-d", db,
        "-v", "ON_ERROR_STOP=1", "-X", "-At",
    ]
    if sql is not None:
        cmd += ["-c", sql]
    else:
        cmd += ["-f", "-"]
    proc = subprocess.run(
        cmd,
        input=(stdin_sql or "") if sql is None else "",
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise VerifyError(
            f"psql({user}) 失败 (exit {proc.returncode}): {proc.stderr.strip()}"
        )
    return proc.stdout.strip()


def quote_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def table_exists(container: str, admin: str, db: str, table: str) -> bool:
    out = psql(
        container, admin, db,
        f"SELECT to_regclass('public.{table}') IS NOT NULL;",
    )
    return out == "t"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="验证真实部署卷的两张指标表可写")
    parser.add_argument("--container", default="sqlmate-pg", help="PostgreSQL 容器名")
    parser.add_argument("--db", default="olist", help="目标数据库")
    parser.add_argument("--admin-user", default="olist", help="管理员/初始化账号")
    parser.add_argument("--state-user", default="olist_state", help="指标写入账号")
    parser.add_argument("--init-sql", default=str(DEFAULT_INIT_SQL), help="建表脚本")
    parser.add_argument("--out", default=None, help="JSON 报告输出路径")
    parser.add_argument("--keep-rows", action="store_true", help="保留测试行（默认清理）")
    args = parser.parse_args(argv)

    result: dict[str, Any] = {
        "container": args.container,
        "db": args.db,
        "state_user": args.state_user,
        "tables": {},
        "checks": {},
        "cleaned": False,
    }
    request_id = "verify-metrics-" + uuid.uuid4().hex[:12]
    result["request_id"] = request_id

    try:
        tables = ("web_request_metrics", "web_llm_usage")
        existing = {t: table_exists(args.container, args.admin_user, args.db, t) for t in tables}
        result["tables"]["before"] = existing

        if not all(existing.values()):
            init_sql = Path(args.init_sql)
            if not init_sql.is_file():
                raise VerifyError(f"建表脚本不存在：{init_sql}")
            psql(
                args.container, args.admin_user, args.db,
                stdin_sql=init_sql.read_text(encoding="utf-8"),
            )
            result["tables"]["initialized"] = True
        else:
            result["tables"]["initialized"] = False

        after = {t: table_exists(args.container, args.admin_user, args.db, t) for t in tables}
        result["tables"]["after"] = after
        if not all(after.values()):
            raise VerifyError("补跑 06_web_metrics.sql 后仍有指标表缺失")

        # 2. 权限校验：SELECT/INSERT 齐全，UPDATE/DELETE 不应授予
        grants_rows = psql(
            args.container, args.admin_user, args.db,
            "SELECT table_name, privilege_type FROM information_schema.role_table_grants "
            f"WHERE grantee = {quote_literal(args.state_user)} "
            "AND table_name IN ('web_request_metrics', 'web_llm_usage');",
        ).splitlines()
        grants: dict[str, set[str]] = {t: set() for t in tables}
        for line in grants_rows:
            parts = line.split("|")
            if len(parts) == 2:
                grants.setdefault(parts[0], set()).add(parts[1])
        result["checks"]["grants"] = {t: sorted(grants[t]) for t in tables}
        for t in tables:
            if not {"SELECT", "INSERT"}.issubset(grants[t]):
                raise VerifyError(f"{args.state_user} 缺少 {t} 的 SELECT/INSERT 权限")
            if {"UPDATE", "DELETE"} & grants[t]:
                raise VerifyError(f"{args.state_user} 不应拥有 {t} 的 UPDATE/DELETE 权限")

        # 3. 以 olist_state 身份写入（走真实账号权限，不使用管理员）
        psql(
            args.container, args.state_user, args.db,
            "INSERT INTO web_request_metrics "
            "(request_id, session_id, route, method, status, latency_ms, "
            " rate_limited, budget_blocked, error_code, clarify_turns, repair_turns, "
            " env, release) VALUES "
            f"({quote_literal(request_id)}, 'verify-session', '/api/ask', 'POST', 200, 123, "
            " false, false, NULL, 1, 0, 'verify', 'verify-metrics');",
        )
        psql(
            args.container, args.state_user, args.db,
            "INSERT INTO web_llm_usage "
            "(request_id, session_id, role, model, input_tokens, output_tokens, "
            " total_tokens, est_cost, error_code, env, release) VALUES "
            f"({quote_literal(request_id)}, 'verify-session', 'generation', 'verify-model', "
            " 1000, 500, 1500, 0.003000, NULL, 'verify', 'verify-metrics');",
        )
        result["checks"]["insert"] = "ok"

        # 3b. 确认 olist_state 不能修改/删除指标行
        denied = {}
        for verb in ("UPDATE", "DELETE"):
            sql = (
                f"{verb} web_request_metrics SET status = 500 "
                f"WHERE request_id = {quote_literal(request_id)};"
                if verb == "UPDATE"
                else f"DELETE FROM web_request_metrics WHERE request_id = {quote_literal(request_id)};"
            )
            proc = subprocess.run(
                ["docker", "exec", "-i", args.container, "psql", "-U", args.state_user,
                 "-d", args.db, "-v", "ON_ERROR_STOP=1", "-X", "-At", "-c", sql],
                text=True, capture_output=True, check=False,
            )
            denied[verb] = proc.returncode != 0
        result["checks"]["state_cannot_mutate"] = denied
        if not all(denied.values()):
            raise VerifyError("olist_state 成功执行了 UPDATE/DELETE，权限收敛失效")

        # 4. 读回逐字段比对
        req = psql(
            args.container, args.state_user, args.db,
            "SELECT request_id, session_id, route, method, status, latency_ms, "
            "clarify_turns, env, release FROM web_request_metrics "
            f"WHERE request_id = {quote_literal(request_id)};",
        ).split("|")
        usage = psql(
            args.container, args.state_user, args.db,
            "SELECT request_id, role, model, input_tokens, output_tokens, total_tokens, "
            "est_cost, env, release FROM web_llm_usage "
            f"WHERE request_id = {quote_literal(request_id)};",
        ).split("|")
        expected_req = [
            request_id, "verify-session", "/api/ask", "POST", "200", "123",
            "1", "verify", "verify-metrics",
        ]
        expected_usage = [
            request_id, "generation", "verify-model", "1000", "500", "1500",
            "0.003000", "verify", "verify-metrics",
        ]
        if req != expected_req:
            raise VerifyError(f"web_request_metrics 读回不符：{req}")
        if usage != expected_usage:
            raise VerifyError(f"web_llm_usage 读回不符：{usage}")
        result["checks"]["readback"] = "ok"

        # 4b. 复现 build_summary 的核心聚合（含 rate_counters 对账）
        agg_req = psql(
            args.container, args.state_user, args.db,
            "SELECT count(*), count(*) FILTER (WHERE status >= 400), "
            "COALESCE(percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms), 0), "
            "count(*) FILTER (WHERE rate_limited), count(*) FILTER (WHERE budget_blocked), "
            "count(*) FILTER (WHERE error_code = 'llm_error') "
            "FROM web_request_metrics "
            "WHERE ts >= now() - make_interval(days => 7) AND env = 'verify';",
        )
        agg_model = psql(
            args.container, args.state_user, args.db,
            "SELECT model, role, COALESCE(sum(input_tokens), 0), "
            "COALESCE(sum(output_tokens), 0), COALESCE(sum(total_tokens), 0), "
            "COALESCE(sum(est_cost), 0) FROM web_llm_usage "
            "WHERE ts >= now() - make_interval(days => 7) AND env = 'verify' "
            "GROUP BY model, role ORDER BY 6 DESC;",
        )
        agg_daily = psql(
            args.container, args.state_user, args.db,
            "SELECT (ts AT TIME ZONE 'UTC')::date, COALESCE(sum(total_tokens), 0), "
            "COALESCE(sum(est_cost), 0) FROM web_llm_usage "
            "WHERE ts >= now() - make_interval(days => 7) AND env = 'verify' "
            "GROUP BY 1 ORDER BY 1;",
        )
        agg_budget = psql(
            args.container, args.state_user, args.db,
            "SELECT split_part(key, ':', 3), COALESCE(sum(value), 0) FROM rate_counters "
            "WHERE key LIKE 'budget:%%' AND expires_at > now() GROUP BY 1 ORDER BY 1;",
        )
        if agg_req.split("|") != ["1", "0", "123", "0", "0", "0"]:
            raise VerifyError(f"请求聚合不符：{agg_req}")
        if agg_model.split("|") != ["verify-model", "generation", "1000", "500", "1500", "0.003000"]:
            raise VerifyError(f"模型聚合不符：{agg_model}")
        result["checks"]["summary_aggregation"] = {
            "requests": agg_req,
            "models": agg_model,
            "daily": agg_daily,
            "budget_days": len(agg_budget.splitlines()) if agg_budget else 0,
        }

        # 5. 清理测试行
        if args.keep_rows:
            result["cleaned"] = False
        else:
            for t in tables:
                psql(
                    args.container, args.admin_user, args.db,
                    f"DELETE FROM {t} WHERE request_id = {quote_literal(request_id)};",
                )
            leftovers = psql(
                args.container, args.admin_user, args.db,
                "SELECT (SELECT count(*) FROM web_request_metrics WHERE request_id = "
                f"{quote_literal(request_id)}) + (SELECT count(*) FROM web_llm_usage "
                f"WHERE request_id = {quote_literal(request_id)});",
            )
            if leftovers != "0":
                raise VerifyError(f"测试行清理残留：{leftovers}")
            result["cleaned"] = True

        result["ok"] = True
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.out:
            out = Path(args.out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"报告已写入 {out}", file=sys.stderr)
        return 0
    except VerifyError as exc:
        result["ok"] = False
        result["error"] = str(exc)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
