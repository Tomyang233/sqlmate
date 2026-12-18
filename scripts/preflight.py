#!/usr/bin/env python3
"""交付前自检：把正式 CI/CD 覆盖不到、但演示依赖的本地链路先跑一遍。

用法：
    uv run python scripts/preflight.py
    uv run python scripts/preflight.py --skip-docker

检查项：
1. `.env` 是否存在（只判断存在，不读取内容到输出）；
2. `docker compose config` 能否解析（未安装 docker 时跳过）；
3. 沙箱 DSN（`SQLMATE_DSN`）连通、业务表存在、账号不可写业务表；
4. 限流 DSN（`WEB_STATE_DSN`）连通，用事务内原子计数往返验证多 worker 共享计数，
   探测结束整体回滚，不留下计数残留；
5. 会话 DSN（`SESSION_DSN`）连通、checkpointer 迁移版本为 9、账号只可写会话表；
6. LLM 配置是否齐全（只查配置，不发起模型调用、不产生费用）。

输出只含角色名与检查结论，DSN 中的账号口令会被替换为 `***`；退出码 1 表示存在 fail。
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

# 脚本直跑时 sys.path[0] 是 scripts/，需把项目根加入才能 import sqlmate。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg

from sqlmate.settings import ENV_FILE, PROJECT_ROOT, Settings, get_settings

EXPECTED_CHECKPOINT_VERSION = 9
CONNECT_TIMEOUT_S = 3
_CREDENTIALS = re.compile(r"://[^@/\s]+@")

Connect = Callable[[str], Any]
Runner = Callable[[], "subprocess.CompletedProcess[str]"]


@dataclass(frozen=True)
class Check:
    """单条自检结果：status 取 ok / warn / fail / skip。"""

    name: str
    status: str
    detail: str


def _scrub(text: str) -> str:
    """抹掉连接串里的账号口令，避免自检输出泄露凭据。"""
    return _CREDENTIALS.sub("://***@", text)


def _connect(dsn: str) -> Any:
    return psycopg.connect(dsn, connect_timeout=CONNECT_TIMEOUT_S)


def _fetch_one(
    conn: Any,
    sql: str,
    params: Sequence[Any] = (),
) -> tuple[Any, ...] | None:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
    return row


def check_env_file(env_file: Path = ENV_FILE) -> Check:
    if env_file.exists():
        return Check("env", "ok", ".env 已存在（内容不打印）")
    return Check("env", "fail", "缺少 .env：cp .env.example .env 后填入真实口令")


def _run_compose() -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "compose", "config", "--quiet"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def check_compose(*, skip: bool = False, runner: Runner | None = None) -> Check:
    if skip:
        return Check("compose", "skip", "按参数跳过 docker compose 校验")
    run = runner or _run_compose
    try:
        result = run()
    except FileNotFoundError:
        return Check("compose", "skip", "未安装 docker，跳过 compose 校验")
    except subprocess.TimeoutExpired:
        return Check("compose", "fail", "docker compose config 超时")
    if result.returncode == 0:
        return Check("compose", "ok", "compose 配置解析通过")
    lines = (result.stderr or result.stdout or "无输出").strip().splitlines()
    return Check("compose", "fail", f"compose 配置解析失败：{_scrub(lines[-1])}")


def check_sandbox(dsn: str, connect: Connect | None = None) -> Check:
    connect = connect or _connect
    try:
        with connect(dsn) as conn:
            info = _fetch_one(
                conn,
                "SELECT current_user, to_regclass('public.orders') IS NOT NULL",
            )
            if info is None:
                return Check("sandbox", "fail", "无法读取当前账号信息")
            role, has_orders = str(info[0]), bool(info[1])
            if not has_orders:
                return Check("sandbox", "fail", "缺少业务表：先启动数据库并完成 db/init 导入")
            row = _fetch_one(
                conn,
                "SELECT has_table_privilege(current_user, 'public.orders', 'INSERT')",
            )
            if row is not None and bool(row[0]):
                return Check("sandbox", "warn", f"角色 {role} 可写业务表，沙箱隔离被削弱")
            return Check("sandbox", "ok", f"角色 {role} 可查业务表且无写权限")
    except Exception as exc:  # 连接类异常统一转成 fail，不中断其它检查
        return Check("sandbox", "fail", f"连接失败：{_scrub(str(exc))}")


_SESSION_TABLES_SQL = (
    "SELECT to_regclass('session_state.checkpoint_migrations') IS NOT NULL, "
    "to_regclass('session_state.checkpoints') IS NOT NULL"
)


def check_session(dsn: str, connect: Connect | None = None) -> Check:
    connect = connect or _connect
    try:
        with connect(dsn) as conn:
            info = _fetch_one(conn, "SELECT current_user, current_setting('search_path')")
            if info is None:
                return Check("session", "fail", "无法读取当前账号信息")
            role, search_path = str(info[0]), str(info[1])
            if "session_state" not in search_path:
                return Check(
                    "session",
                    "fail",
                    "search_path 不含 session_state：SESSION_DSN 需带 "
                    "options=-csearch_path%3Dsession_state",
                )
            tables = _fetch_one(conn, _SESSION_TABLES_SQL)
            if tables is None or not (bool(tables[0]) and bool(tables[1])):
                return Check("session", "fail", "缺少会话表：重建数据卷或补跑 db/init/07_session_state.sql")
            version_row = _fetch_one(conn, "SELECT max(v) FROM checkpoint_migrations")
            version = int(version_row[0]) if version_row is not None and version_row[0] is not None else -1
            if version != EXPECTED_CHECKPOINT_VERSION:
                return Check(
                    "session",
                    "fail",
                    f"checkpointer 迁移版本为 {version}，应为 {EXPECTED_CHECKPOINT_VERSION}："
                    "核对 langgraph-checkpoint-postgres 与 07_session_state.sql",
                )
            writable = _fetch_one(
                conn,
                "SELECT has_table_privilege(current_user, 'session_state.checkpoints', 'INSERT')",
            )
            if writable is None or not bool(writable[0]):
                return Check("session", "fail", f"角色 {role} 无会话表写权限")
            readable = _fetch_one(
                conn,
                "SELECT has_table_privilege(current_user, 'public.orders', 'SELECT')",
            )
            if readable is not None and bool(readable[0]):
                return Check("session", "warn", f"角色 {role} 可读业务表，会话账号越权")
            return Check("session", "ok", f"角色 {role} 迁移版本 {version}，仅可写会话表")
    except Exception as exc:
        return Check("session", "fail", f"连接失败：{_scrub(str(exc))}")


_RATE_UPSERT_SQL = (
    "INSERT INTO rate_counters (key, value, expires_at) "
    "VALUES (%s, 1, now() + interval '1 minute') "
    "ON CONFLICT (key) DO UPDATE SET value = rate_counters.value + 1 "
    "RETURNING value"
)


def check_rate_store(dsn: str, connect: Connect | None = None) -> Check:
    """用同一事务内两次自增验证共享计数，结束整体回滚，不落任何计数。"""
    connect = connect or _connect
    conn: Any = None
    try:
        conn = connect(dsn)
        role_row = _fetch_one(conn, "SELECT current_user")
        exists = _fetch_one(conn, "SELECT to_regclass('public.rate_counters') IS NOT NULL")
        if exists is None or not bool(exists[0]):
            conn.rollback()
            return Check("rate_store", "fail", "缺少 rate_counters：补跑 db/init/05_rate_limit.sql")
        first = _fetch_one(conn, _RATE_UPSERT_SQL, ("preflight:smoke",))
        second = _fetch_one(conn, _RATE_UPSERT_SQL, ("preflight:smoke",))
        conn.rollback()
        if (
            first is None
            or second is None
            or int(second[0]) != int(first[0]) + 1
        ):
            return Check("rate_store", "fail", "原子计数未递增，多 worker 限流可能失真")
        role = str(role_row[0]) if role_row is not None else "unknown"
        return Check("rate_store", "ok", f"角色 {role} 原子计数往返正常（已回滚）")
    except Exception as exc:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
        return Check("rate_store", "fail", f"连接或写入失败：{_scrub(str(exc))}")
    finally:
        if conn is not None:
            conn.close()


def check_llm(settings: Settings) -> Check:
    missing = []
    if not settings.llm_model.strip():
        missing.append("LLM_MODEL")
    if not settings.llm_api_key.get_secret_value().strip():
        missing.append("LLM_API_KEY")
    if missing:
        return Check(
            "llm",
            "warn",
            f"未配置 {' / '.join(missing)}：问答与评测不可用，离线页面仍可查看",
        )
    return Check("llm", "ok", f"模型 {settings.llm_model} 已配置（未发起调用）")


def run_checks(settings: Settings | None = None, *, skip_docker: bool = False) -> list[Check]:
    cfg = settings if settings is not None else get_settings()
    checks = [
        check_env_file(),
        check_compose(skip=skip_docker),
        check_sandbox(cfg.sqlmate_dsn),
    ]
    if cfg.web_state_dsn:
        checks.append(check_rate_store(cfg.web_state_dsn))
    else:
        checks.append(
            Check("rate_store", "warn", "未配置 WEB_STATE_DSN：限流降级为单进程内存，多 worker 限额会放大")
        )
    if cfg.session_dsn:
        checks.append(check_session(cfg.session_dsn))
    else:
        checks.append(
            Check("session", "warn", "未配置 SESSION_DSN：刷新 / 重启不能恢复澄清会话")
        )
    checks.append(check_llm(cfg))
    return checks


def render(checks: Sequence[Check]) -> str:
    lines = [f"[{item.status:<4}] {item.name:<11} {item.detail}" for item in checks]
    counts = {status: sum(1 for item in checks if item.status == status) for status in ("fail", "warn", "skip", "ok")}
    lines.append(
        f"合计：ok {counts['ok']} / warn {counts['warn']} / skip {counts['skip']} / fail {counts['fail']}"
    )
    return "\n".join(lines)


def exit_code(checks: Sequence[Check]) -> int:
    return 1 if any(item.status == "fail" for item in checks) else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="交付前本地自检（不调用模型、不写业务数据）")
    parser.add_argument("--skip-docker", action="store_true", help="跳过 docker compose 配置校验")
    args = parser.parse_args(argv)
    checks = run_checks(skip_docker=bool(args.skip_docker))
    print(render(checks))
    return exit_code(checks)


if __name__ == "__main__":
    sys.exit(main())
