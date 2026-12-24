"""在受保护的隔离 PostgreSQL 验证 D22 Web 请求和实际查询结果。"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

import psycopg
from fastapi.testclient import TestClient

from verify import (ROOT, VerificationError, docker_environment, expect_denied, isolated_dsn,
                    require, role_connections, verify_container)

from sqlmate.execution.pool import close_pools
from sqlmate.orchestration.preference_store import PostgresPreferenceStore
from sqlmate.settings import Settings
from sqlmate.web.demo import demo_reports
from sqlmate.web.demo.demo_access import DemoAccess
from sqlmate.web.demo.demo_identity import DemoIdentity
from sqlmate.web.demo.session_authorization import DelegatedOrderGrant, ProtectedSession, QueryPolicy
from sqlmate.web.sessions.session_graph import InvalidOption
from sqlmate.web.security import InMemoryRateLimitStore


OWNER_A = "a" * 32
OWNER_B = "b" * 32
OWN_ORDER_IDS = {"d22-order-a-old", "d22-order-a-latest"}
_STARTUP_MESSAGES = (
    "connection refused", "connection timed out", "timeout expired",
    "server closed the connection unexpectedly", "could not receive data from server",
    "connection reset by peer", "database system is starting up", "database system is shutting down",
)


def _authentication_failure(error: psycopg.Error) -> bool:
    if error.sqlstate and error.sqlstate.startswith("28"):
        return True
    # libpq 建连失败有时没有 SQLSTATE，只匹配已知文案，原文始终留在进程内。
    message = str(error).lower()
    return any(phrase in message for phrase in (
        "password authentication failed", "no password supplied", "no pg_hba.conf entry",
    ))


def _database_failure(stage: str, error: psycopg.Error) -> VerificationError:
    state = error.sqlstate or ""
    code = f"SQLSTATE {state}" if re.fullmatch(r"[A-Z0-9]{5}", state) else type(error).__name__
    if _authentication_failure(error):
        hint = (
            "。请在本机核对 DATABASE_URL 的口令与隔离库初始化口令是否一致。"
            if stage == "连接隔离库管理员" else "。临时测试角色登录失败。"
        )
    else:
        hint = "。"
    return VerificationError(f"隔离验证在「{stage}」失败（{code}）{hint}")


@contextmanager
def _database_stage(stage: str):
    try:
        yield
    except psycopg.Error as error:
        raise _database_failure(stage, error) from None


def _connect_admin(dsn: str) -> psycopg.Connection:
    deadline = monotonic() + 25
    with _database_stage("连接隔离库管理员"):
        while True:
            try:
                return psycopg.connect(dsn, autocommit=True)
            except psycopg.OperationalError as error:
                if _authentication_failure(error):
                    raise
                transient = error.sqlstate == "57P03" or any(
                    phrase in str(error).lower() for phrase in _STARTUP_MESSAGES
                )
                if not transient:
                    raise
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise VerificationError(
                        "隔离库 TCP 连接仍不可用。请在 db/migration-test 执行 ./pg-test.sh status 检查容器健康状态。"
                    ) from None
                sleep(min(1.0, remaining))


def _seed(admin: psycopg.Connection) -> None:
    with admin.transaction():
        admin.execute("""INSERT INTO public.customers(customer_id, customer_unique_id) VALUES
            ('d22-customer-a1', %s), ('d22-customer-a2', %s), ('d22-customer-b', %s)
            ON CONFLICT DO NOTHING""", (OWNER_A, OWNER_A, OWNER_B))
        admin.execute("""INSERT INTO public.orders(order_id, customer_id, order_status, order_purchase_timestamp) VALUES
            ('d22-order-a-old', 'd22-customer-a1', 'delivered', '2018-08-01'),
            ('d22-order-a-latest', 'd22-customer-a2', 'delivered', '2018-10-15'),
            ('d22-order-b', 'd22-customer-b', 'delivered', '2018-11-02') ON CONFLICT DO NOTHING""")
        admin.execute("""INSERT INTO public.order_items(order_id, order_item_id, product_id, seller_id) VALUES
            ('d22-order-a-old', 1, 'd22-expired-product', 'd22-seller'),
            ('d22-order-a-latest', 1, 'd22-product-a', 'd22-seller'),
            ('d22-order-b', 1, 'd22-product-b', 'd22-seller'),
            ('d22-order-b', 2, 'd22-product-b', 'd22-seller') ON CONFLICT DO NOTHING""")


def _publish(config: Path, *, revoked: bool = False, conflict: bool = False) -> None:
    temporary = config.with_suffix(".new")
    temporary.write_text(json.dumps({"schema_version": 1, "bindings": [
        {"account": "a", "customer_unique_id": OWNER_A, "enabled": not revoked,
         "binding_version": 2 if revoked else 1},
        {"account": "b", "customer_unique_id": OWNER_A if revoked or conflict else OWNER_B, "enabled": True,
         "binding_version": 2 if revoked else 1},
    ]}), encoding="utf-8")
    temporary.replace(config)


def _frame(response, event: str) -> dict:
    require(response.status_code == 200, "查询入口没有返回 SSE。")
    for frame in response.text.split("\n\n"):
        lines = frame.splitlines()
        if len(lines) == 2 and lines[0] == f"event: {event}":
            return json.loads(lines[1].removeprefix("data: "))
    raise VerificationError(f"缺少 {event} 事件。")


def _headers(token: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"} if token else {}


def _ask(client, question: str, token: str | None = None, **payload):
    return client.post("/api/ask", json={"question": question, **payload}, headers=_headers(token))


def _answer_payload(clarification: dict, option: str = "all") -> dict:
    return {
        "session_id": clarification["session_id"], "interaction_id": clarification["interaction_id"],
        "slot": clarification["slot"], "option_id": option,
    }


def _answer(client, payload: dict, token: str | None):
    return client.post("/api/answer", json=payload, headers=_headers(token))


def _propose_time_range(client: TestClient, token: str, value: str, interaction: dict | None = None) -> dict:
    if interaction is None:
        interaction = _frame(_ask(client, "本人订单", token), "clarification")
    candidate = client.post("/api/preferences/propose", headers=_headers(token), json={
        "session_id": interaction["session_id"], "interaction_id": interaction["interaction_id"],
        "key": "time_range", "value": value,
    })
    require(candidate.status_code == 200, "时间偏好的待确认项创建失败。")
    confirmation_id = candidate.json().get("confirmation_id")
    require(isinstance(confirmation_id, str) and confirmation_id, "偏好待确认项缺少确认 ID。")
    return {"session_id": interaction["session_id"], "confirmation_id": confirmation_id}


def _visible_preferences(client: TestClient, token: str) -> dict:
    response = client.get("/api/preferences", headers=_headers(token))
    require(response.status_code == 200, "查看偏好失败。")
    return response.json()["preferences"]


@contextmanager
def _web_app(settings: Settings, *, deletion_only: bool = False):
    def forbidden(*args, **kwargs):
        raise VerificationError("D22 请求进入模型调用链。")

    def forbidden_sql(*args, **kwargs):
        raise VerificationError("偏好删除验证不应执行业务 SQL。")

    with ExitStack() as stack:
        # Web 在导入时构造观测中间件。隔离设置须在首次导入前生效。
        stack.enter_context(patch("sqlmate.settings.get_settings", return_value=settings))
        from sqlmate.web import app as web

        stack.enter_context(patch.object(web, "settings", settings))
        stack.enter_context(patch.object(web, "rate_limit_store", InMemoryRateLimitStore()))
        for entry in ("run_question", "resume_question", "run_clarification", "run_first_turn"):
            stack.enter_context(patch.object(web, entry, forbidden))
        if deletion_only:
            stack.enter_context(patch.object(demo_reports, "execute_sql", forbidden_sql))
            stack.enter_context(patch.object(web, "prune_sessions_if_due", lambda *args, **kwargs: 0))
        yield web


def _verify_preference_deletion(client: TestClient, token: str) -> None:
    headers = _headers(token)
    key = "time_range"

    saved = _propose_time_range(client, token, "rolling_30d")
    require(client.post("/api/preferences/confirm", headers=headers, json=saved).status_code == 200,
            "偏好删除验证未能建立已确认的值。")
    stale = _propose_time_range(client, token, "calendar_month")
    require(_visible_preferences(client, token).get(key) == "rolling_30d",
            "删除前未读到原值，或待确认项已提前覆盖原值。")

    deleted = client.post("/api/preferences/delete", headers=headers, json={"key": key})
    require(deleted.status_code == 200 and deleted.json() == {"ok": True}, "Web 删除偏好失败。")
    require(key not in _visible_preferences(client, token), "删除后仍可查看偏好键。")
    require(client.post("/api/preferences/confirm", headers=headers, json=stale).status_code == 404,
            "删除前的待确认项在删除后仍可写入。")
    require(key not in _visible_preferences(client, token), "重放旧确认后重新出现了已删除的偏好键。")


def _verify_memory_fallback(
    client: TestClient, token: str, admin: psycopg.Connection, web, settings: Settings,
) -> None:
    headers = _headers(token)
    question = "本人订单（可用默认时间范围）"

    def confirm(value: str) -> None:
        candidate = _propose_time_range(client, token, value)
        require(client.post("/api/preferences/confirm", headers=headers, json=candidate).status_code == 200,
                "回退验证未能写入偏好。")

    def delete() -> None:
        response = client.post("/api/preferences/delete", headers=headers, json={"key": "time_range"})
        require(response.status_code == 200 and response.json() == {"ok": True}, "回退验证未能删除偏好。")

    def expect_fallback(reason: str, **payload) -> None:
        pending = _frame(_ask(client, question, token, **payload), "clarification")
        require(pending["slot"] == "time_range" and pending["default_option_id"] == "all"
                and [option["id"] for option in pending["options"]] == ["all", "rolling_30d"],
                f"{reason}时未恢复原澄清选项和默认项。")
        rows = _frame(_answer(client, _answer_payload(pending), token), "result")["rows"]
        require({row[0] for row in rows} == OWN_ORDER_IDS,
                f"{reason}时作答未返回绑定客户的全部订单。")

    delete()
    expect_fallback("偏好缺失")
    confirm("calendar_month")
    expect_fallback("偏好不适用于当前模板")
    confirm("rolling_30d")
    adopted = _ask(client, question, token)
    require("event: clarification\n" not in adopted.text, "新会话命中偏好后仍发出重复澄清。")
    require([row[0] for row in _frame(adopted, "result")["rows"]] == ["d22-order-a-latest"],
            "有效偏好未应用到实际订单行。")
    session_id = _frame(adopted, "session")["session_id"]
    explicit = _frame(_ask(client, "本人订单（全部订单）", token), "result")
    require({row[0] for row in explicit["rows"]} == OWN_ORDER_IDS, "显式时间范围未覆盖偏好。")
    required = _frame(_ask(client, "本人订单", token), "clarification")
    require(required["slot"] == "time_range" and required["default_option_id"] == "all"
            and [option["id"] for option in required["options"]] == ["rolling_30d", "all"],
            "偏好命中时必答澄清的排序或原默认项错误。")
    answered = _frame(_answer(client, _answer_payload(required, "all"), token), "result")
    require({row[0] for row in answered["rows"]} == OWN_ORDER_IDS, "本轮作答未覆盖偏好。")
    with patch.object(web, "settings", settings.model_copy(update={"web_d22_memory_enabled": False})):
        expect_fallback("Memory 开关关闭")

    # 会话表仍可用。真实偏好读取因表锁触发语句超时，同一请求应继续原澄清流程。
    with admin.transaction():
        admin.execute("SET LOCAL idle_in_transaction_session_timeout = '10s'")
        admin.execute("LOCK TABLE session_state.memory_preferences IN ACCESS EXCLUSIVE MODE NOWAIT")
        expect_fallback("偏好读取超时", session_id=session_id)
    recovered = _frame(_ask(client, question, token, session_id=session_id), "result")
    require([row[0] for row in recovered["rows"]] == ["d22-order-a-latest"],
            "偏好表解锁后，同一会话未重新采用有效偏好。")
    delete()
    expect_fallback("删除后在已打开会话提问", session_id=session_id)
    expect_fallback("删除后在新会话提问")


def _verify_preference_isolation(
    client: TestClient, other_client: TestClient, token_a: str, token_b: str, pending: dict,
) -> dict:
    headers_a, headers_b = _headers(token_a), _headers(token_b)
    key_payload = {"key": "time_range"}
    # 回退用例已清理 A 的该键。B 先建立不同值，便于核对两个所有者各自可见的内容。
    saved_b = _propose_time_range(client, token_b, "calendar_month")
    require(client.post("/api/preferences/confirm", headers=headers_b, json=saved_b).status_code == 200,
            "未能为第二账号建立不同时间偏好。")

    saved_a = _propose_time_range(client, token_a, "rolling_30d", pending)
    other = _frame(_ask(other_client, "本人订单", token_a), "clarification")
    require(other["session_id"] != saved_a["session_id"], "跨会话验证复用了首个会话。")
    require("time_range" not in _visible_preferences(other_client, token_a), "未确认偏好已在另一会话可见。")
    require(client.post("/api/preferences/propose", headers=headers_b, json={
        "session_id": pending["session_id"], "interaction_id": pending["interaction_id"],
        "key": "time_range", "value": "calendar_month",
    }).status_code == 404, "其他账号可在首个账号的会话中创建偏好候选。")
    require(client.post("/api/preferences/confirm", headers=headers_b, json=saved_a).status_code == 404,
            "其他账号可确认首个账号的偏好。")
    require(client.post("/api/preferences/confirm", headers=headers_a, json=saved_a).status_code == 200,
            "会话所有者未能确认偏好。")
    require(_visible_preferences(other_client, token_a).get("time_range") == "rolling_30d",
            "另一客户端未读到已确认的偏好。")

    rejected = _propose_time_range(other_client, token_a, "calendar_month", other)
    require(other_client.post("/api/preferences/reject", headers=headers_a, json=rejected).status_code == 200,
            "另一会话未能拒绝候选偏好。")
    require(other_client.post("/api/preferences/confirm", headers=headers_a, json=rejected).status_code == 404,
            "被拒绝的偏好候选仍可确认。")
    require(_visible_preferences(other_client, token_a).get("time_range") == "rolling_30d",
            "拒绝候选后未保留原偏好。")
    require(_visible_preferences(client, token_b).get("time_range") == "calendar_month",
            "第二账号未读取到自己的时间偏好。")
    require(client.post("/api/preferences/delete", headers=headers_b, json=key_payload).status_code == 200,
            "第二账号未能删除自己的时间偏好。")
    require("time_range" not in _visible_preferences(client, token_b), "第二账号的时间偏好仍可见。")
    require(client.get("/api/preferences").status_code == 403, "匿名请求可查看偏好。")
    require(client.post("/api/preferences/delete", json=key_payload).status_code == 403, "匿名请求可删除偏好。")
    require(_visible_preferences(other_client, token_a).get("time_range") == "rolling_30d",
            "他人删除或匿名删除改变了首个账号的偏好。")
    return saved_a


def _verify_query_scope(client: TestClient, token: str, public_rows: list) -> None:
    view = PostgresPreferenceStore.view

    def view_with_stale_customer(store: PostgresPreferenceStore, owner) -> dict:
        # 模拟旧数据中属于另一客户的偏好，保持线上校验与真实业务 SQL 路径。
        return {**view(store, owner), "preferred_customer": OWNER_B}

    with patch.object(PostgresPreferenceStore, "view", autospec=True, side_effect=view_with_stale_customer) as read, \
            patch.object(demo_reports, "execute_sql", wraps=demo_reports.execute_sql) as execute:
        public = _frame(_ask(client, "近一月热销商品", token), "result")
        require(public["rows"] == public_rows, "已登录的公开热销查询改变了全局范围。")
        require(read.call_count == 0, "公开热销查询读取了已登录账号的偏好。")
        require(execute.call_count == 1 and execute.call_args.kwargs["params"] is None,
                "公开热销查询注入了客户参数。")

        pending = _frame(_ask(client, "本人订单", token), "clarification")
        require(read.call_count == 1 and read.call_args.args[1:] == ((OWNER_A, "a", 1),),
                "本人订单未按当前绑定读取一次偏好。")
        owned = _frame(_answer(client, _answer_payload(pending), token), "result")
        require(execute.call_count == 2 and execute.call_args.kwargs["params"] == {
            "owner_id": OWNER_A, "rolling": False,
        }, "本人订单 SQL 参数未使用服务端绑定。")
        require({row[0] for row in owned["rows"]} == OWN_ORDER_IDS, "失效客户偏好改变了订单查询范围。")


def _verify_web(settings: Settings, identity: DemoIdentity, admin: psycopg.Connection) -> None:
    token_a, token_b = identity.issue("a"), identity.issue("b")

    with _web_app(settings) as web:
        with TestClient(web.app) as client:
            forged = client.post("/api/ask", json={"question": "本人订单", "customer_unique_id": OWNER_A},
                                 headers={"X-User": "a"})
            require(_frame(forged, "error")["code"] == "demo_query_denied", "自报身份被接受。")
            require(_frame(_ask(client, "本人订单", token_a, customer_unique_id=OWNER_B), "error")
                    ["code"] == "demo_query_denied", "请求客户参数切换了归属。")
            require(_frame(_ask(client, "全平台金额汇总", token_a), "error")["code"] == "demo_query_denied",
                    "敏感查询未被默认拒绝。")
            initial = _frame(_ask(client, "本人订单", token_a), "clarification")
            stale = _answer_payload(initial)

        # 关闭首个客户端后从新的 Web 请求恢复，状态只来自 PostgreSQL。
        with TestClient(web.app) as client:
            require(_frame(_answer(client, stale, token_b), "error")["code"] == "session_not_found",
                    "其他账号恢复了受保护会话。")
            require(_frame(_answer(client, stale, None), "error")["code"] == "session_not_found",
                    "匿名请求恢复了受保护会话。")
            require(_frame(_ask(client, "本人订单", token_b, session_id=stale["session_id"]), "error")
                    ["code"] == "session_not_found", "其他账号覆盖了受保护会话。")
            current = _frame(_ask(client, "本人订单", token_a, session_id=stale["session_id"]), "clarification")
            require(_frame(_answer(client, stale, token_a), "error")["code"] == "no_pending_clarification",
                    "迟到作答命中新交互。")
            payload = _answer_payload(current)
            with ThreadPoolExecutor(max_workers=2) as executor:
                replies = list(executor.map(lambda _: _answer(client, payload, token_a), range(2)))
            accepted = [reply for reply in replies if "event: result\n" in reply.text]
            require(len(accepted) == 1, "并发恢复时同一个待答项被处理多次。")
            result = _frame(accepted[0], "result")
            require({row[0] for row in result["rows"]} == OWN_ORDER_IDS, "本人订单范围错误。")
            require(result["columns"] == ["order_id", "order_status", "order_purchase_timestamp"], "本人订单列超出模板。")
            b = _frame(_ask(client, "本人订单", token_b), "clarification")
            require([row[0] for row in _frame(_answer(client, _answer_payload(b), token_b), "result")["rows"]]
                    == ["d22-order-b"], "第二账号查询混入其他用户订单。")
            rolling = _frame(_ask(client, "本人订单", token_a), "clarification")
            require([row[0] for row in _frame(_answer(client, _answer_payload(rolling, "rolling_30d"), token_a),
                                             "result")["rows"]] == ["d22-order-a-latest"], "滚动窗口未限定到本人订单。")
            public = _frame(_ask(client, "近一月热销商品"), "result")
            require(public["columns"] == ["product_id", "units_sold"] and public["rows"]
                    == [["d22-product-b", 2], ["d22-product-a", 1]], "全局热销范围或输出列错误。")
            require(_frame(_ask(client, "近一月热销商品", token_a), "result")["rows"] == public["rows"],
                    "登录身份改变了全局查询范围。")

            with patch.dict(demo_reports._REPORTS, {"own_orders": replace(
                demo_reports._REPORTS["own_orders"], policy=QueryPolicy("customer", True),
            )}):
                require(_frame(_ask(client, "本人订单", token_a), "error")["code"] == "demo_query_denied",
                        "有效身份自动获得了敏感访问权限。")
                granted = True

                def with_test_grant(config: Settings) -> DemoAccess:
                    return DemoAccess(config, sensitive_access=lambda token, report: granted and token == token_a)

                with patch.object(web, "DemoAccess", with_test_grant):
                    pending = _frame(_ask(client, "本人订单", token_a), "clarification")
                    granted = False
                    require(_frame(_answer(client, _answer_payload(pending), token_a), "error")
                            ["code"] == "session_not_found", "恢复复用了上一次敏感授权。")
                    granted = True
                    require({row[0] for row in _frame(_answer(client, _answer_payload(pending), token_a), "result")
                             ["rows"]} == OWN_ORDER_IDS, "独立授权绕过了客户范围。")

            _verify_memory_fallback(client, token_a, admin, web, settings)

            pending = _frame(_ask(client, "本人订单", token_a), "clarification")
            with TestClient(web.app) as other_client:
                confirm = _verify_preference_isolation(client, other_client, token_a, token_b, pending)
            _verify_query_scope(client, token_a, public["rows"])

            _publish(settings.web_d22_bindings_path, conflict=True)
            require(_frame(_ask(client, "本人订单", token_a), "error")["code"] == "demo_query_denied",
                    "冲突绑定仍可查询本人订单。")
            require(_frame(_answer(client, _answer_payload(pending), token_a), "error")["code"] == "session_not_found",
                    "冲突绑定仍可恢复受保护会话。")
            require(_frame(_ask(client, "近一月热销商品", token_a), "result")["rows"] == public["rows"],
                    "冲突绑定阻断或改变了公开全局查询。")
            _publish(settings.web_d22_bindings_path, revoked=True)
            new_token = identity.issue("b")
            for token in (token_a, new_token):
                require(_frame(_answer(client, _answer_payload(pending), token), "error")
                        ["code"] == "session_not_found", "撤销或改绑后仍可恢复旧会话。")
                require(client.post("/api/preferences/confirm", headers=_headers(token), json=confirm).status_code == 404,
                        "撤销或改绑后仍可确认旧偏好。")
            require(client.get("/api/preferences", headers=_headers(token_a)).status_code == 403,
                    "撤销账号仍能查看偏好。")
            require(_frame(_ask(client, "近一月热销商品", token_a), "result")["rows"] == public["rows"],
                    "撤销后公开全局查询未能回退。")


def _verify_delegated_orders(settings: Settings, identity: DemoIdentity, admin: psycopg.Connection) -> None:
    token = identity.issue("a")
    grant = DelegatedOrderGrant(ProtectedSession("a", OWNER_A, 1, QueryPolicy("customer", False)), OWNER_B)
    access = DemoAccess(settings, delegated_orders=grant)
    question = "隔离验收客户订单"
    default_question = f"{question}（允许默认客户）"

    def expect_rows(outcome, expected: set[str]) -> None:
        result = outcome.execution
        require(result is not None and result.ok and result.columns == [
            "order_id", "order_status", "order_purchase_timestamp",
        ] and {row[0] for row in result.rows} == expected, "隔离客户模板返回的订单行或列错误。")

    def expect_pending(outcome, options: list[str], reason: str) -> None:
        require(outcome.execution is None and outcome.pending is not None
                and outcome.pending.default_option_id == "primary"
                and [option["id"] for option in outcome.pending.options] == options
                and outcome.memory_decision is not None and outcome.memory_decision.reason == reason,
                "隔离客户模板的澄清选项或 Memory 决策错误。")

    def answer_primary(service: DemoAccess, outcome) -> None:
        answered = service.resume_clarification(
            token, outcome.session_id, outcome.interaction_id, "customer", "primary",
        )
        expect_rows(answered, OWN_ORDER_IDS)
        require(answered.candidate_ref == 1, "客户 A 的最终候选引用错误。")

    require(access.delete_preference(token, "preferred_customer"), "无法重置合成账号的常用客户偏好。")
    initial = access.begin_query(token, question, None, None)
    expect_pending(initial, ["primary", "secondary"], "missing")
    confirmation = access.propose_preference(
        token, initial.session_id, initial.interaction_id, "preferred_customer", OWNER_B,
    )
    require(confirmation is not None and access.confirm_preference(token, initial.session_id, confirmation),
            "无法确认客户 B 为常用客户。")
    try:
        applied = access.begin_query(token, default_question, None, None)
        expect_rows(applied, {"d22-order-b"})
        require(applied.pending is None and applied.candidate_ref == 2 and applied.memory_decision is not None
                and applied.memory_decision.status == "adopted", "未在新会话采用客户 B。")
        ranked = access.begin_query(token, question, None, None)
        expect_pending(ranked, ["secondary", "primary"], "confirmation_required")
        require(ranked.suggested_candidate_ref == 2, "客户 B 的推荐候选引用错误。")
        answer_primary(access, ranked)
        explicit = access.begin_query(token, f"{question}（客户 A）", None, None)
        expect_rows(explicit, OWN_ORDER_IDS)
        require(explicit.memory_decision is not None and explicit.memory_decision.reason == "explicit_option",
                "显式指定客户 A 未覆盖常用客户。")

        stale = access.begin_query(token, question, None, None)
        revoked = DemoAccess(settings, delegated_orders=replace(grant, secondary_customer_id=None))
        fallback = revoked.begin_query(token, default_question, None, None)
        expect_pending(fallback, ["primary"], "invalid_value")
        answer_primary(revoked, fallback)
        try:
            revoked.resume_clarification(token, stale.session_id, stale.interaction_id, "customer", "secondary")
        except InvalidOption:
            pass
        else:
            raise VerificationError("撤权后仍能从旧澄清选择客户 B。")

        with admin.transaction():
            admin.execute("SET LOCAL idle_in_transaction_session_timeout = '10s'")
            admin.execute("LOCK TABLE session_state.memory_preferences IN ACCESS EXCLUSIVE MODE NOWAIT")
            fallback = access.begin_query(token, default_question, None, None)
            expect_pending(fallback, ["primary", "secondary"], "read_error")
            answer_primary(access, fallback)

        with patch.object(PostgresPreferenceStore, "view", side_effect=AssertionError("全局查询读取了偏好")):
            public = access.begin_query(token, "近一月热销商品", None, None)
        require(public.execution is not None and public.execution.ok
                and public.execution.columns == ["product_id", "units_sold"]
                and {"d22-product-a", "d22-product-b"} <= {row[0] for row in public.execution.rows}
                and public.memory_decision is not None and public.memory_decision.reason == "scope_ineligible",
                "全局模板的聚合范围或 Memory 决策错误。")
    finally:
        require(access.delete_preference(token, "preferred_customer"), "无法删除本次验收偏好。")

    for session_id in (None, applied.session_id):
        fallback = access.begin_query(token, default_question, session_id, None)
        expect_pending(fallback, ["primary", "secondary"], "missing")
        answer_primary(access, fallback)


def main(*, deletion_only: bool = False, delegated_only: bool = False) -> None:
    dsn, port = isolated_dsn()
    for name in tuple(os.environ):
        if name.startswith("PG") or name == "SENTRY_DSN":
            del os.environ[name]
    verify_container(port, docker_environment())
    with TemporaryDirectory(prefix="sqlmate-d22-verify-") as directory:
        work = Path(directory)
        with _connect_admin(dsn) as admin, _database_stage("核对隔离库与准备测试角色"):
            identity = admin.execute("SELECT current_database(), current_user, current_setting('server_version_num')").fetchone()
            require(identity is not None and identity[:2] == ("olist", "olist") and 160000 <= int(identity[2]) < 170000,
                    "未连接到预期的 PostgreSQL 16 隔离库。")
            if deletion_only:
                tables = admin.execute("SELECT to_regclass('session_state.demo_sessions'), "
                                       "to_regclass('session_state.memory_preferences')").fetchone()
                require(tables is not None and all(tables), "隔离库尚未应用 09 和 10 会话迁移。")
                connections = role_connections(admin, dsn, ("olist_session", "olist_ro"))
            else:
                migration = (ROOT / "db/init/10_demo_sessions.sql").read_text(encoding="utf-8")
                admin.execute(migration)
                admin.execute(migration)
                connections = role_connections(admin, dsn)
                _seed(admin)
        if not deletion_only:
            with _database_stage("以 olist_ro 登录并检查会话表权限"), \
                    psycopg.connect(connections["olist_ro"], autocommit=True) as conn:
                expect_denied(conn, "SELECT 1 FROM session_state.demo_sessions", "olist_ro 读会话")
            with _database_stage("以 olist_session 登录并检查订单表权限"), \
                    psycopg.connect(connections["olist_session"], autocommit=True) as conn:
                expect_denied(conn, "SELECT 1 FROM public.orders", "olist_session 读订单")

        pool, config = work / "pool.json", work / "bindings.json"
        if deletion_only:
            account = {"account": "web_delete_check", "customer_unique_id": secrets.token_hex(16)}
            pool.write_text(json.dumps({"customers": [account]}), encoding="utf-8")
            config.write_text(json.dumps({"schema_version": 1, "bindings": [
                {**account, "enabled": True, "binding_version": 1},
            ]}), encoding="utf-8")
        else:
            pool.write_text(json.dumps({"customers": [
                {"account": "a", "customer_unique_id": OWNER_A}, {"account": "b", "customer_unique_id": OWNER_B},
            ]}), encoding="utf-8")
            _publish(config)
        signing_key = secrets.token_hex(32)
        settings = Settings(
            _env_file=None,
            web_d22_enabled=True, web_d22_memory_enabled=not deletion_only,
            web_d22_signing_key=signing_key, web_d22_bindings_path=config,
            web_d22_customer_pool_path=pool, session_dsn=connections["olist_session"],
            sqlmate_dsn=connections["olist_ro"], web_rate_limit_per_minute=200,
            web_state_dsn=None, web_rate_limit_backend="memory", web_metrics_enabled=False, sentry_dsn=None,
        )
        demo_identity = DemoIdentity(key=signing_key.encode(), bindings_path=config, customer_pool_path=pool)
        if deletion_only:
            with _database_stage("Web 删除偏好与旧确认重放"), _web_app(settings, deletion_only=True) as web:
                with TestClient(web.app) as client:
                    _verify_preference_deletion(client, demo_identity.issue("web_delete_check"))
            print("D22 Web 偏好删除验证通过：删除后查看不到该键，删除前的待确认项返回 404，重放后该键仍缺失。")
            return
        if delegated_only:
            with _connect_admin(dsn) as admin, _database_stage("常用客户偏好与真实 SQL 验证"):
                _verify_delegated_orders(settings, demo_identity, admin)
            print("D22 常用客户隔离 PostgreSQL 验证通过：采纳、排序、显式选择、撤权、删除、读失败和全局跳过。")
            return
        with _connect_admin(dsn) as admin, _database_stage("Web 会话与真实 SQL 验证"):
            _verify_web(settings, demo_identity, admin)
    print("D22 Web 与隔离 PostgreSQL 验证通过：会话恢复、并发作答、偏好确认与拒绝、跨用户与匿名隔离、"
          "绑定冲突与撤销改绑、显式口径优先、Memory 回退和查询范围隔离。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--delegated-orders-only", action="store_true", help="仅验证隔离授权模板的常用客户偏好")
    modes.add_argument("--preference-deletion-only", action="store_true", help="仅验证 Web 偏好删除和旧确认重放")
    args = parser.parse_args()
    try:
        main(deletion_only=args.preference_deletion_only, delegated_only=args.delegated_orders_only)
    except VerificationError as exc:
        sys.exit(str(exc))
    except (psycopg.Error, OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f"隔离验证未通过（{type(exc).__name__}）。")
    finally:
        close_pools()
