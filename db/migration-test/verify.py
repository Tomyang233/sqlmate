"""在已启动的 Compose 隔离库验证偏好迁移，通过后清理测试卷。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PROJECT = "sqlmate-mig-test"
CONTAINER = f"{PROJECT}-pg"
MIGRATION = ROOT / "db/init/09_session_preferences.sql"
TABLE = "session_state.memory_preferences"

os.environ["SQLMATE_SKIP_DOTENV"] = "1"
sys.path.insert(0, str(ROOT))

from sqlmate.orchestration.preference_store import PostgresPreferenceStore
from sqlmate.web.demo.demo_identity import DemoIdentity
from sqlmate.web.demo.memory_preferences import MemoryPreferences, PendingPreference
from sqlmate.web.demo.session_authorization import QueryPolicy, SessionAuthorization


class VerificationError(RuntimeError):
    pass


def require(condition: object, message: str) -> None:
    if not condition:
        raise VerificationError(message)


def isolated_dsn() -> tuple[str, str]:
    url = os.environ.get("DATABASE_URL")
    require(url, "请从宿主机环境传入 DATABASE_URL。")
    params = conninfo_to_dict(url)
    host, port = params.get("host"), params.get("port", "")
    require(host in ("127.0.0.1", "localhost") and not params.get("hostaddr"), "数据库必须位于 IPv4 回环地址。")
    require(port.isascii() and port.isdecimal() and 0 < int(port) <= 65535 and int(port) != 5432,
            "必须指定隔离端口，禁止连接 5432。")
    require(params.get("dbname") == "olist" and params.get("user") == "olist" and params.get("password"),
            "DATABASE_URL 必须包含隔离库 olist 管理员的连接参数。")
    port = str(int(port))
    dsn = make_conninfo(host="127.0.0.1", port=port, dbname="olist", user="olist",
                        password=params["password"], connect_timeout=5)
    return dsn, port


def docker_environment() -> dict[str, str]:
    env = {name: value for name, value in os.environ.items()
           if not name.startswith(("COMPOSE_", "MIG_TEST_PG_", "PG"))
           and name not in ("DATABASE_URL", "DOCKER_CONTEXT")}
    host = env.get("DOCKER_HOST", "unix:///var/run/docker.sock")
    require(host.startswith("unix:///"), "需要宿主机的本地 Docker Unix socket。")
    env.update(DOCKER_HOST=host, COMPOSE_PROJECT_NAME=PROJECT, COMPOSE_DISABLE_ENV_FILE="1")
    return env


def verify_container(port: str, env: dict[str, str]) -> str:
    fields = (".Id", ".State.Running", '.Config.Labels', ".NetworkSettings.Ports", ".Mounts")
    template = "\n".join(f"{{{{json {field}}}}}" for field in fields)
    inspection = subprocess.run(
        ["docker", "inspect", "--type", "container", "--format", template, CONTAINER],
        cwd=HERE, env=env, check=True, capture_output=True, text=True, timeout=15,
    )
    container_id, running, labels, ports, mounts = map(json.loads, inspection.stdout.splitlines())
    labels = labels or {}
    require(running and labels.get("com.docker.compose.project") == PROJECT
            and labels.get("com.docker.compose.service") == "postgres", "目标不是已启动的隔离库。")
    require((ports or {}).get("5432/tcp") == [{"HostIp": "127.0.0.1", "HostPort": port}],
            "DATABASE_URL 的端口与隔离容器公布的回环端口不一致。")
    require(any(mount.get("Type") == "volume" and mount.get("Name") == f"{PROJECT}_pgdata"
                and mount.get("Destination") == "/var/lib/postgresql/data" for mount in (mounts or [])),
            "隔离容器未挂载预期的专用数据卷。")
    return container_id


def role_connections(
    admin: psycopg.Connection, dsn: str, roles: tuple[str, ...] = ("olist_session", "olist_ro", "olist_state"),
) -> dict[str, str]:
    connections = {}
    for role in roles:
        password = secrets.token_hex(24)
        verifier = admin.pgconn.encrypt_password(password.encode(), role.encode(), b"scram-sha-256")
        admin.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role), sql.Literal(verifier.decode())))
        connections[role] = make_conninfo(dsn, user=role, password=password)
    return connections


def expect_denied(conn: psycopg.Connection, statement: str, label: str) -> None:
    try:
        with conn.transaction(force_rollback=True):
            conn.execute(statement)
    except psycopg.errors.InsufficientPrivilege:
        return
    raise VerificationError(f"发现权限越界（{label}）。")


def verify_permissions(connections: dict[str, str]) -> None:
    with psycopg.connect(connections["olist_session"], autocommit=True) as session:
        row = session.execute(
            "SELECT current_user, has_table_privilege(%s::text, 'SELECT'), "
            "has_table_privilege(%s::text, 'INSERT'), has_table_privilege(%s::text, 'UPDATE')", (TABLE,) * 3
        ).fetchone()
        require(row == ("olist_session", True, True, True), "olist_session 缺少偏好表读写权限。")
        expect_denied(session, "DELETE FROM session_state.memory_preferences WHERE false", "删除偏好表行")
        expect_denied(session, "CREATE TABLE session_state.migration_verification_probe (id int)", "创建会话表")
        expect_denied(session, "SELECT 1 FROM public.orders LIMIT 0", "读取业务表")
        expect_denied(session, "SELECT 1 FROM public.rate_counters LIMIT 0", "读取限流表")

    with psycopg.connect(connections["olist_ro"], autocommit=True) as readonly:
        row = readonly.execute("SELECT current_user, current_setting('transaction_read_only')").fetchone()
        require(row == ("olist_ro", "on"), "olist_ro 的连接不是只读。")
        readonly.execute("SELECT 1 FROM public.orders LIMIT 0")
        expect_denied(readonly, "SELECT 1 FROM session_state.memory_preferences LIMIT 0", "只读角色读取偏好表")

    with psycopg.connect(connections["olist_state"], autocommit=True) as state:
        require(state.execute("SELECT current_user").fetchone() == ("olist_state",), "未以实际 olist_state 登录。")
        state.execute("SELECT 1 FROM public.rate_counters LIMIT 0")
        expect_denied(state, "SELECT 1 FROM session_state.memory_preferences LIMIT 0", "状态角色读取偏好表")


def verify_lifecycle(admin: psycopg.Connection, connections: dict[str, str], work: Path) -> None:
    owner_a, owner_b = secrets.token_hex(16), secrets.token_hex(16)
    pool, config = work / "pool.json", work / "bindings.json"
    accounts = [{"account": "verify_a", "customer_unique_id": owner_a},
                {"account": "verify_b", "customer_unique_id": owner_b}]
    pool.write_text(json.dumps({"customers": accounts}), encoding="utf-8")
    config.write_text(json.dumps({"schema_version": 1, "bindings": [
        dict(account, enabled=True, binding_version=1) for account in accounts
    ]}), encoding="utf-8")

    dsn = connections["olist_session"]
    store = PostgresPreferenceStore(dsn)
    identity = DemoIdentity(key=secrets.token_bytes(32), bindings_path=config, customer_pool_path=pool)
    service = MemoryPreferences(identity, store)
    auth = SessionAuthorization(identity)
    token_a, token_b = identity.issue("verify_a"), identity.issue("verify_b")
    policy = QueryPolicy("customer", sensitive=False)
    sessions = {sid: auth.authorize_query(token_a, policy) for sid in ("a1", "a2")}
    owner = (owner_a, "verify_a", 1)

    def propose(value: str, session_id: str = "a1") -> PendingPreference:
        decision = sessions[session_id]
        if decision is None or decision.protected_session is None:
            raise VerificationError("无法建立合成受保护会话。")
        pending = service.propose(token_a, session_id, decision.protected_session, "time_range", value)
        if pending is None:
            raise VerificationError("未生成偏好待确认项。")
        return pending

    def confirm(pending: PendingPreference, token: str = token_a) -> bool:
        return service.confirm(token, pending.session_id, pending.session, pending, pending.confirmation_id)

    first = propose("calendar_month")
    require(service.view(token_a) == {}, "未确认的候选已进入偏好表。")
    require(confirm(first) and confirm(first) and store.revision(owner, "time_range") == 1,
            "确认或幂等确认失败。")

    migration = MIGRATION.read_text(encoding="utf-8")
    for _ in range(2):
        admin.execute(migration)
        require(store.revision(owner, "time_range") == 1 and service.view(token_a) == {"time_range": "calendar_month"},
                "重复迁移改变了已存偏好。")
        verify_permissions(connections)
    print("09 迁移重复应用两次，已存数据和角色权限均通过检查。", flush=True)

    later = propose("rolling_30d", "a2")
    second_service = MemoryPreferences(identity, PostgresPreferenceStore(dsn))
    require(second_service.view(token_a) == {"time_range": "calendar_month"}, "第二个会话无法读取已确认偏好。")
    require(not confirm(later, token_b) and service.view(token_b) == {}, "发现跨用户偏好访问。")
    require(confirm(later) and not confirm(first) and second_service.view(token_a) == {"time_range": "rolling_30d"},
            "替换或旧确认失效检查失败。")
    stale = propose("calendar_month")
    require(service.delete(token_a, "time_range") and service.delete(token_a, "time_range")
            and second_service.view(token_a) == {} and not confirm(stale), "删除或迟到确认隔离失败。")

    saved = propose("calendar_month")
    require(confirm(saved), "删除后无法重新确认偏好。")
    config.write_text(json.dumps({"schema_version": 1, "bindings": [
        {"account": "verify_a", "customer_unique_id": owner_a, "enabled": False, "binding_version": 2},
        {"account": "verify_b", "customer_unique_id": owner_a, "enabled": True, "binding_version": 2},
    ]}), encoding="utf-8")
    new_token = identity.issue("verify_b")
    require(service.view(token_a) is None and not service.delete(token_a, "time_range") and not confirm(saved),
            "撤销后的旧账号仍可操作偏好。")
    require(service.view(new_token) == {} and not confirm(saved, new_token)
            and store.view(owner) == {"time_range": "calendar_month"}, "改绑后仍可访问归档偏好。")
    print("确认、替换、查看、删除、跨会话复用和撤销隔离均通过。", flush=True)


def main() -> None:
    dsn, port = isolated_dsn()
    for name in tuple(os.environ):
        if name.startswith("PG"):
            del os.environ[name]
    env = docker_environment()
    container = verify_container(port, env)
    with TemporaryDirectory(prefix="sqlmate-pg-verify-") as directory, psycopg.connect(dsn, autocommit=True) as admin:
        identity = admin.execute("SELECT current_database(), current_user, current_setting('server_version_num')").fetchone()
        require(identity is not None and identity[:2] == ("olist", "olist") and 160000 <= int(identity[2]) < 170000,
                "未连接到预期的 PostgreSQL 16 隔离库。")
        connections = role_connections(admin, dsn)
        verify_permissions(connections)
        print("各角色真实登录和权限验证通过。", flush=True)
        verify_lifecycle(admin, connections, Path(directory))

    require(verify_container(port, env) == container, "测试容器已更换，保留数据卷。")
    try:
        subprocess.run(["./pg-test.sh", "clean"], cwd=HERE, env=env, check=True, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        raise VerificationError("验证已通过，但清理命令未成功完成。") from exc
    print("所有验证通过，隔离容器和数据卷已清理。")


if __name__ == "__main__":
    try:
        main()
    except VerificationError as exc:
        sys.exit(str(exc))
    except psycopg.Error as exc:
        sys.exit(f"PostgreSQL 验证失败（{type(exc).__name__}，SQLSTATE {exc.sqlstate or '未知'}）。")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f"隔离库验证未完成（{type(exc).__name__}）。")
