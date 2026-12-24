"""在受保护的隔离 PostgreSQL 运行冻结的 dev Memory 双臂配对。"""

from __future__ import annotations

import argparse
import json
import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import UUID, uuid4, uuid5

import psycopg

from verify import VerificationError, docker_environment, isolated_dsn, require, role_connections, verify_container
from verify_web import _connect_admin, _database_stage

from sqlmate.evaluation.memory_pair import (
    SANDBOX_MAX_ROWS, SANDBOX_TIMEOUT_MS, Arm, Case, Item, Plan,
    adjudicate, decision_record, load_plan, verify_pair, write_pair,
)
from sqlmate.execution.pool import close_pools
from sqlmate.execution.sandbox import SandboxResult, execute_sql
from sqlmate.settings import Settings
from sqlmate.web.demo.demo_access import DemoAccess
from sqlmate.web.demo.demo_identity import DemoIdentity
from sqlmate.web.demo.session_authorization import DelegatedOrderGrant, ProtectedSession, QueryPolicy
from sqlmate.web.sessions.session_graph import SessionGraphError

_GOLD_SQL = """
SELECT orders.order_id, orders.order_status, orders.order_purchase_timestamp
FROM public.orders AS orders
JOIN public.customers AS customers ON customers.customer_id = orders.customer_id
WHERE orders.order_id = ANY(%(order_ids)s)
  AND customers.customer_unique_id = %(gold_customer)s
"""


def _plan_fixture(plan: Plan, namespace: UUID) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    customers = {alias: uuid5(namespace, alias).hex for alias in plan.users}
    customer_rows = {alias: f"memory-pair-{namespace.hex}-{alias}" for alias in plan.users}
    orders = {order.id: f"memory-pair-{namespace.hex}-{order.id}" for order in plan.orders}
    return customers, customer_rows, orders


@contextmanager
def _seeded_snapshot(admin, plan, customers, customer_rows, orders):
    with admin.transaction(), admin.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO public.customers(customer_id, customer_unique_id) VALUES (%s, %s)",
            [(customer_rows[alias], customers[alias]) for alias in plan.users],
        )
        cursor.executemany(
            "INSERT INTO public.orders(order_id, customer_id, order_status, order_purchase_timestamp) "
            "VALUES (%s, %s, %s, %s)",
            [(orders[row.id], customer_rows[row.owner], row.status, row.purchased_at) for row in plan.orders],
        )
    try:
        yield
    finally:
        with admin.transaction():
            admin.execute("DELETE FROM public.orders WHERE order_id = ANY(%s)", (list(orders.values()),))
            admin.execute("DELETE FROM public.customers WHERE customer_id = ANY(%s)", (list(customer_rows.values()),))


def _accounts(work: Path, customers: dict[str, str], prefix: str, case: Case) -> dict[str, str]:
    accounts = {alias: f"{prefix}-{case.id}-{alias}" for alias in customers}
    members = [{"account": account, "customer_unique_id": customers[alias]} for alias, account in accounts.items()]
    (work / "pool.json").write_text(json.dumps({"customers": members}), encoding="utf-8")
    (work / "bindings.json").write_text(json.dumps({
        "schema_version": 1,
        "bindings": [{**member, "enabled": True, "binding_version": 1} for member in members],
    }), encoding="utf-8")
    return accounts


@contextmanager
def _isolated_case(admin, accounts):
    """每臂从无会话、无偏好开始，清理只限本轮已生成的合成账号。"""
    account_ids = list(accounts.values())
    for table in ("memory_preferences", "demo_sessions"):
        existing = admin.execute(
            f"SELECT EXISTS (SELECT 1 FROM session_state.{table} WHERE account = ANY(%s))",
            (account_ids,),
        ).fetchone()
        require(existing == (False,), "合成账号包含上次会话或偏好")
    try:
        yield
    finally:
        with admin.transaction():
            admin.execute("DELETE FROM session_state.demo_sessions WHERE account = ANY(%s)", (account_ids,))
            admin.execute("DELETE FROM session_state.memory_preferences WHERE account = ANY(%s)", (account_ids,))


def _access(settings, case, alias, customers, accounts) -> DemoAccess:
    secondary_alias = next(other for other in customers if other != alias)
    grant = None
    if case.question.startswith("隔离验收客户订单"):
        grant = DelegatedOrderGrant(
            ProtectedSession(accounts[alias], customers[alias], 1, QueryPolicy("customer", False)),
            customers[secondary_alias],
        )
    return DemoAccess(settings, delegated_orders=grant)


def run_case(
    settings: Settings, identity: DemoIdentity, case: Case, customers: dict[str, str],
    accounts: dict[str, str], gold: SandboxResult,
) -> Item:
    """执行同一套会话脚本，只有调用方的 Memory 开关在两臂不同。"""
    writer = _access(settings, case, case.owner, customers, accounts)
    reader = _access(settings, case, case.reader, customers, accounts)
    owner_token = identity.issue(accounts[case.owner])
    reader_token = identity.issue(accounts[case.reader])
    require(writer.view_preferences(owner_token) == {} and reader.view_preferences(reader_token) == {},
            "冻结首会话的偏好初态不为空")
    first = writer.begin_query(owner_token, "本人订单（全部订单）", None, None)
    require(first.execution is not None and first.execution.ok and not first.execution.truncated,
            "首会话未能执行，配对初态无效")
    preference = case.preference
    expected_owner_preferences = {}
    if preference is not None:
        value = customers[preference.value] if preference.key == "preferred_customer" else preference.value
        confirmation = writer.propose_preference(
            owner_token, first.session_id, first.interaction_id, preference.key, value,
        )
        require(confirmation is not None and writer.confirm_preference(owner_token, first.session_id, confirmation),
                "冻结的首会话偏好确认失败")
        if case.delete:
            require(writer.delete_preference(owner_token, preference.key), "冻结的删除操作失败")
        else:
            expected_owner_preferences[preference.key] = value

    owner_preferences = writer.view_preferences(owner_token)
    reader_preferences = reader.view_preferences(reader_token)
    require(owner_preferences is not None and reader_preferences is not None, "无法核对合成账号偏好状态")
    require(owner_preferences == expected_owner_preferences,
            "首会话确认或删除后的存量与冻结状态不一致")
    visible = preference is not None and preference.key in reader_preferences

    outcome = None
    decision = None
    new_session = False
    turns = 0
    terminal = "query_rejected"
    started = perf_counter()
    try:
        outcome = reader.begin_query(reader_token, case.question, None, None)
        new_session = outcome.session_id != first.session_id
        decision = outcome.memory_decision
        if outcome.pending is not None:
            turns = 1
            suggested_ref = outcome.suggested_candidate_ref
            terminal = "pending_clarification"
            if case.answer is not None:
                outcome = reader.resume_clarification(
                    reader_token, outcome.session_id, outcome.interaction_id, outcome.pending.slot, case.answer,
                )
                if decision is not None:
                    decision = decision.after_clarification(suggested_ref, outcome.candidate_ref)
        if outcome.execution is not None:
            terminal = "completed" if outcome.execution.ok and not outcome.execution.truncated else "execution_failed"
    except SessionGraphError:
        terminal = "query_rejected"

    elapsed_ms = round((perf_counter() - started) * 1000)
    prediction = outcome.execution if outcome is not None else None
    return Item(
        id=case.id, memory=decision_record(decision), confirmed=preference is not None, deleted=case.delete,
        preference_visible=visible, new_session=new_session, clarification_turns=turns,
        final_candidate_ref=outcome.candidate_ref if outcome is not None else None,
        terminal=terminal, elapsed_ms=elapsed_ms, ex=adjudicate(gold, prediction),
    )


def _gold(
    settings: Settings, case: Case, orders: dict[str, str], customers: dict[str, str],
) -> SandboxResult:
    result = execute_sql(
        _GOLD_SQL, dsn=settings.sqlmate_dsn, max_rows=SANDBOX_MAX_ROWS, statement_timeout_ms=SANDBOX_TIMEOUT_MS,
        params={
            "order_ids": [orders[order_id] for order_id in case.gold_orders],
            "gold_customer": customers[case.gold_customer],
        },
    )
    require(result.ok and not result.truncated and result.row_count == len(case.gold_orders),
            "冻结 gold 未完整执行，配对无效")
    return result


def run_postgresql(output: Path) -> dict:
    plan = load_plan()
    if output.exists():
        raise ValueError("产物目录已存在")
    dsn, port = isolated_dsn()
    verify_container(port, docker_environment())
    namespace = uuid4()
    customers, customer_rows, orders = _plan_fixture(plan, namespace)
    arms: dict[Arm, list[Item]] = {"off": [], "on": []}
    with TemporaryDirectory(prefix="sqlmate-memory-pair-") as workspace, _connect_admin(dsn) as admin:
        with _database_stage("Memory 配对角色与数据快照"):
            server = admin.execute("SELECT current_database(), current_setting('server_version_num')").fetchone()
            require(server is not None and server[0] == "olist" and 160000 <= int(server[1]) < 170000,
                    "目标不是预期的 PostgreSQL 16 隔离库")
            connections = role_connections(admin, dsn, ("olist_session", "olist_ro"))
        work = Path(workspace)
        key = uuid4().hex + uuid4().hex
        settings = Settings(
            _env_file=None, session_dsn=connections["olist_session"], sqlmate_dsn=connections["olist_ro"],
            web_d22_signing_key=key, web_d22_bindings_path=work / "bindings.json",
            web_d22_customer_pool_path=work / "pool.json",
            web_sandbox_max_rows=SANDBOX_MAX_ROWS, web_sandbox_timeout_ms=SANDBOX_TIMEOUT_MS,
            llm_seed=42, llm_temperature=0.0, llm_enable_thinking=False, knowledge_enabled=False,
            planning_enabled=False,
        )
        identity = DemoIdentity(
            key=key.encode(), bindings_path=settings.web_d22_bindings_path,
            customer_pool_path=settings.web_d22_customer_pool_path,
        )
        with _database_stage("Memory 配对执行"), _seeded_snapshot(admin, plan, customers, customer_rows, orders):
            for case in plan.cases:
                accounts = _accounts(work, customers, f"mem-{namespace.hex}", case)
                gold = _gold(settings, case, orders, customers)
                for arm in ("off", "on"):
                    with _isolated_case(admin, accounts):
                        configured = settings.model_copy(update={"web_d22_memory_enabled": arm == "on"})
                        arms[arm].append(run_case(configured, identity, case, customers, accounts, gold))
    write_pair(output, plan, arms, mode="postgresql")
    return verify_pair(output)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        report = run_postgresql(args.output)
    except VerificationError as exc:
        parser.exit(1, f"{exc}\n")
    except (OSError, ValueError, psycopg.Error, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Memory 配对执行失败（{type(exc).__name__}）\n")
    finally:
        close_pools()
    print(f"Memory 配对 {len(report['pairs'])} 对，验收通过 {report['accepted']}，结果在 {args.output}")
    for gate, passed in report["gates"].items():
        if not passed:
            print(f"未通过 {gate}")
    return 0 if report["accepted"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
