from __future__ import annotations

import importlib
import json
import shutil
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

from sqlmate.evaluation import memory_pair
from sqlmate.evaluation.memory_pair import adjudicate, load_plan, summarize_pair, verify_pair, write_pair
from sqlmate.execution import sandbox
from sqlmate.execution.sandbox import SandboxResult
from sqlmate.settings import Settings
from sqlmate.web.demo import demo_access
from sqlmate.web.demo.demo_identity import DemoIdentity


@pytest.fixture
def runner(monkeypatch):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "db/migration-test"))
    return importlib.import_module("evaluate_memory_pair")


@pytest.fixture
def paired(tmp_path, monkeypatch, runner):
    plan = load_plan()
    sessions, preferences = {}, {}
    namespace = UUID(int=10)
    customers, _, order_ids = runner._plan_fixture(plan, namespace)
    source = {
        order_ids[order.id]: (
            customers[order.owner], (order_ids[order.id], order.status, datetime.fromisoformat(order.purchased_at)),
        )
        for order in plan.orders
    }

    class SessionStore:
        def __init__(self, dsn, ttl_s):
            assert dsn == "synthetic-session"

        @contextmanager
        def transaction(self):
            yield None

        def load(self, cursor, session_id):
            return sessions.get(session_id)

        def insert(self, cursor, session):
            assert session.session_id not in sessions
            sessions[session.session_id] = session

        def update(self, cursor, session):
            assert session.session_id in sessions
            sessions[session.session_id] = session

    class PreferenceStore:
        def __init__(self, dsn):
            assert dsn == "synthetic-session"

        def view(self, owner):
            return {key: value for (saved_owner, key), (value, _) in preferences.items()
                    if owner == saved_owner and value is not None}

        def revision(self, owner, key):
            return preferences.get((owner, key), (None, 0))[1]

        def confirm(self, owner, key, value, confirmation_id, revision):
            if self.revision(owner, key) != revision:
                return False
            preferences[owner, key] = value, revision + 1
            return True

        def delete(self, owner, key):
            preferences[owner, key] = None, self.revision(owner, key) + 1

    class FixturePool:
        @contextmanager
        def connection(self):
            yield self

        @contextmanager
        def cursor(self):
            yield self

        def execute(self, sql, params):
            if "set_config" in sql:
                return
            assert "LIMIT" in sql and "customer_unique_id" in sql
            assert not any(customer in sql for customer in customers.values())
            self.description = [SimpleNamespace(name=name, type_code=0) for name in (
                "order_id", "order_status", "order_purchase_timestamp",
            )]
            if "gold_customer" in params:
                ids = params["order_ids"]
                self.rows = [row for id, (owner, row) in source.items()
                             if id in ids and owner == params["gold_customer"]]
            else:
                self.rows = [row for owner, row in source.values() if owner == params["owner_id"]]
                if params["rolling"] and self.rows:
                    lower = max(row[2] for row in self.rows) - timedelta(days=30)
                    self.rows = [row for row in self.rows if row[2] >= lower]

        def fetchall(self):
            return self.rows

    monkeypatch.setattr(demo_access, "PostgresDemoSessions", SessionStore)
    monkeypatch.setattr(demo_access, "PostgresPreferenceStore", PreferenceStore)
    monkeypatch.setattr(sandbox, "get_pool", lambda dsn: FixturePool())
    settings = Settings(
        _env_file=None, session_dsn="synthetic-session", sqlmate_dsn="synthetic-fixture",
        web_d22_signing_key="s" * 32, web_d22_bindings_path=tmp_path / "bindings.json",
        web_d22_customer_pool_path=tmp_path / "pool.json",
    )
    identity = DemoIdentity(key=b"s" * 32, bindings_path=settings.web_d22_bindings_path,
                            customer_pool_path=settings.web_d22_customer_pool_path)
    arms = {"off": [], "on": []}
    for case in plan.cases:
        accounts = runner._accounts(tmp_path, customers, "synthetic", case)
        gold = runner._gold(settings, case, order_ids, customers)
        for arm in arms:
            sessions.clear()
            preferences.clear()
            current = settings.model_copy(update={"web_d22_memory_enabled": arm == "on"})
            arms[arm].append(runner.run_case(current, identity, case, customers, accounts, gold))
    return plan, arms


def test_dev_memory_pair_round_trip_and_privacy(paired, tmp_path):
    plan, arms = paired
    path = tmp_path / "nested" / "v2-memory-test-double"
    report = write_pair(path, plan, arms, mode="test_double")
    assert verify_pair(path) == report
    assert all(report["gates"].values()) and report["accepted"] is False
    assert report["total"]["off"]["ex"] == report["total"]["on"]["ex"] == 10
    assert report["total"]["on"]["ex_rate"] == 1.0
    assert report["total"]["on"]["completed"] == 10
    assert report["total"]["on"]["turns_observed_mean"] == 0.7
    assert report["total"]["paired_observed_turn_delta_mean"] == -0.2
    assert report["total"]["paired_scored_turn_delta_mean"] == -0.2
    assert report["pairs"][0]["observed_turn_delta"] == -1
    reusable = report["layers"]["reusable"]
    assert reusable["off"]["turns_scored_mean"] == 1
    assert reusable["on"]["turns_scored_mean"] == 0
    assert report["total"]["off"]["false_clarify"]["count"] == 2
    assert report["total"]["on"]["false_clarify"]["count"] == 0
    assert report["total"]["on_memory"]["hits"] == 3
    assert report["total"]["on_memory"]["adopted"] == 2
    assert report["pairs"][5]["on"]["memory"]["status"] == "overridden"
    assert all(row["on"]["new_session"] and row["expected_behavior"] for row in report["pairs"])
    for arm, enabled in (("off", False), ("on", True)):
        serialized = (path / arm / "run.json").read_text()
        assert serialized.startswith('{\n  "stage"')
        metadata = json.loads(serialized)
        assert metadata["pair_id"] == "1230d8e5a0ae6ce5d9462df2c3e07955f1f314d1bc2ac8e3171fb9e3784fbca2"
        assert metadata["memory"]["enabled"] is enabled
        assert metadata["model"] == {"name": None, "seed": 42, "temperature": 0.0, "enable_thinking": False}
        assert metadata["planning"] == metadata["rag"] == {"enabled": False}
        assert metadata["sandbox"] == {"max_rows": 1000, "statement_timeout_ms": 5000}
    serialized_report = (path / "pair.json").read_text()
    assert serialized_report.startswith('{\n  "stage"') and "冻结 dev" in serialized_report
    with pytest.raises(FileExistsError):
        write_pair(path, plan, arms, mode="test_double")
    existing_empty = tmp_path / "existing-empty"
    existing_empty.mkdir()
    with pytest.raises(FileExistsError):
        write_pair(existing_empty, plan, arms, mode="test_double")
    assert not list(existing_empty.iterdir())
    for file in path.rglob("*"):
        if file.is_file():
            serialized = file.read_text(encoding="utf-8")
            for private in ("session_id", "owner_id", "customer_unique_id", "rolling_30d",
                            "本人订单", "order_purchase_timestamp", "synthetic-"):
                assert private not in serialized
    tampered = shutil.copytree(path, tmp_path / "tampered")
    data = tampered / "on" / "items.jsonl"
    lines = data.read_text().splitlines()
    lines[0] = lines[0].replace('{"id"', '{"id":"private-identity","id"', 1)
    data.write_text("\n".join(lines))
    with pytest.raises(ValueError, match="重复字段"):
        verify_pair(tampered)


def test_failure_cannot_earn_saved_turns_or_pass_gate(paired):
    plan, arms = paired
    first = arms["on"][0]
    arms["on"][0] = first.model_copy(update={
        "clarification_turns": 0, "final_candidate_ref": None, "terminal": "query_rejected", "ex": False,
    })
    report = summarize_pair(plan, arms, mode="test_double")
    assert report["pairs"][0]["scored_turn_delta"] == 1
    assert report["total"]["right_to_wrong"] == [first.id]
    assert not report["gates"]["final_ex_not_lower"]
    assert not report["gates"]["frozen_scenarios_pass"]
    with pytest.raises(ValueError, match="完整配对"):
        summarize_pair(plan, {**arms, "off": arms["off"][1:]}, mode="test_double")


def test_gold_failure_invalidates_run_and_comparator_detects_wrong_scope():
    a = SandboxResult(ok=True, columns=["order_id"], rows=[("a",)], row_count=1)
    b = SandboxResult(ok=True, columns=["order_id"], rows=[("b",)], row_count=1)
    assert not adjudicate(a, b)
    assert not adjudicate(a, None)
    with pytest.raises(ValueError, match="整次配对无效"):
        adjudicate(SandboxResult(ok=False), a)


def test_verify_pair_rejects_config_drift(paired, tmp_path):
    plan, arms = paired
    path = tmp_path / "v2-memory-drift"
    write_pair(path, plan, arms, mode="test_double")
    metadata = path / "on" / "run.json"
    modified = json.loads(metadata.read_text())
    modified["planning"]["enabled"] = True
    metadata.write_text(json.dumps(modified))
    with pytest.raises(ValueError, match="运行元信息"):
        verify_pair(path)


def test_postgresql_pair_scope_cleans_only_synthetic_accounts_on_failure(runner):
    class Admin:
        def __init__(self, occupied=False):
            self.occupied = occupied
            self.deletes = []

        @contextmanager
        def transaction(self):
            yield

        def execute(self, sql, params):
            assert params == (["fixture-a", "fixture-b"],)
            if sql.startswith("SELECT EXISTS"):
                return SimpleNamespace(fetchone=lambda: (self.occupied,))
            self.deletes.append(sql)

    accounts = {"A": "fixture-a", "B": "fixture-b"}
    admin = Admin()
    with pytest.raises(RuntimeError, match="abort"):
        with runner._isolated_case(admin, accounts):
            raise RuntimeError("abort")
    assert admin.deletes == [
        "DELETE FROM session_state.demo_sessions WHERE account = ANY(%s)",
        "DELETE FROM session_state.memory_preferences WHERE account = ANY(%s)",
    ]
    occupied = Admin(occupied=True)
    with pytest.raises(runner.VerificationError, match="上次会话"):
        with runner._isolated_case(occupied, accounts):
            pytest.fail("已有的状态不能进入配对")
    assert not occupied.deletes


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda plan: plan["users"].reverse(), "冻结用户"),
        (lambda plan: plan["orders"].append(plan["orders"][0]), "冻结用户"),
        (lambda plan: plan["cases"].append(plan["cases"][0]), "题号重复"),
        (lambda plan: plan["cases"].__setitem__(slice(None), plan["cases"][:2]), "缺少分层"),
        (lambda plan: plan["cases"][0].update(gold_customer="B"), "gold 范围"),
        (lambda plan: plan["cases"][0].update(gold_orders=[]), "gold 范围"),
        (lambda plan: plan["cases"][0]["gold_orders"].append(plan["cases"][0]["gold_orders"][0]), "gold 范围"),
        (lambda plan: plan["cases"][0].update(gold_orders=["unknown"]), "gold 范围"),
        (lambda plan: plan["cases"][0].update(delete=True, preference=None), "须先确认"),
        (lambda plan: plan["orders"][0].update(purchased_at="invalid"), "Invalid isoformat"),
    ],
)
def test_load_plan_rejects_inconsistent_frozen_snapshot(tmp_path, monkeypatch, change, message):
    payload = load_plan().model_dump()
    change(payload)
    path = tmp_path / "plan.json"
    content = json.dumps(payload)
    path.write_text(content)
    monkeypatch.setattr(memory_pair, "PLAN_PATH", path)
    with pytest.raises(ValueError, match="快照不匹配"):
        load_plan()
    monkeypatch.setattr(memory_pair, "PLAN_SHA256", memory_pair.sha256_text(content))
    with pytest.raises(ValueError, match=message):
        load_plan()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("mode", "无法识别"),
        ("report", "与逐题产物不一致"),
        ("root_file", "配对目录包含"),
        ("arm_file", "单臂目录包含"),
        ("array", "须为 JSON 对象"),
    ],
)
def test_verify_pair_rejects_noncanonical_artifacts(paired, tmp_path, change, message):
    plan, arms = paired
    path = tmp_path / "pair"
    report = write_pair(path, plan, arms, mode="postgresql")
    assert report["accepted"] is True
    assert verify_pair(path) == report
    if change == "root_file":
        (path / "extra.txt").touch()
    elif change == "arm_file":
        (path / "off" / "extra.txt").touch()
    else:
        if change == "mode":
            report["mode"] = "unknown"
        elif change == "report":
            report["accepted"] = False
        else:
            report = []
        (path / "pair.json").write_text(json.dumps(report))
    with pytest.raises(ValueError, match=message):
        verify_pair(path)


@pytest.mark.parametrize(
    "change",
    [
        {"ok": False},
        {"truncated": True},
        {"rows": []},
    ],
)
def test_adjudicate_requires_complete_nonempty_gold(change):
    row = SandboxResult(ok=True, columns=["order_id"], rows=[("a",)], row_count=1)
    invalid = SandboxResult(**{**vars(row), **change})
    with pytest.raises(ValueError, match="整次配对无效"):
        adjudicate(invalid, row)
    assert not adjudicate(row, invalid)


def test_pair_gates_reject_invalid_benefits_and_preserve_clear_denominators(paired):
    plan, arms = paired
    off = arms["off"]
    on = arms["on"]
    on[0] = on[0].model_copy(update={"final_candidate_ref": 1})
    report = summarize_pair(plan, arms, mode="postgresql")
    assert report["accepted"] is False
    assert not report["gates"]["reduced_cases_have_correct_terminal"]
    assert report["total"]["off"]["false_clarify"]["ids"] == [off[0].id, off[1].id]
    assert report["total"]["off"]["false_clarify"]["rate"] == 0.6667
    assert report["total"]["on"]["false_clarify"]["upper_bound"] == 1.0
    assert report["layers"]["miss"]["off"]["false_clarify"]["clear_total"] == 0
    assert report["layers"]["miss"]["off"]["false_clarify"]["rate"] is None
    assert report["layers"]["miss"]["off"]["false_clarify"]["upper_bound"] is None
    off[0] = off[0].model_copy(update={"ex": False, "clarification_turns": 0})
    off[1] = off[1].model_copy(update={"clarification_turns": 0})
    on[0] = on[0].model_copy(update={"clarification_turns": 1})
    report = summarize_pair(plan, arms, mode="postgresql")
    assert report["total"]["wrong_to_right"] == [off[0].id]
    assert not report["gates"]["false_clarify_not_higher"]
    for field in ("terminal", "final_candidate_ref"):
        invalid = "execution_failed" if field == "terminal" else None
        on[0] = on[0].model_copy(update={field: invalid})
        with pytest.raises(ValueError, match="EX 通过须有"):
            summarize_pair(plan, arms, mode="postgresql")
        on[0] = on[0].model_copy(update={field: "completed" if field == "terminal" else 2})


def test_pair_gates_distinguish_ties_and_zero_clear_cases(paired):
    plan, arms = paired
    for index in (0, 1):
        arms["on"][index] = arms["on"][index].model_copy(update={"clarification_turns": 1})
    report = summarize_pair(plan, arms, mode="postgresql")
    assert not report["gates"]["reusable_turns_decrease"]
    assert report["gates"]["false_clarify_not_higher"]
    assert report["gates"]["reduced_cases_have_correct_terminal"]
    assert not report["gates"]["frozen_scenarios_pass"]
    no_clear = plan.model_copy(update={
        "cases": [case.model_copy(update={"should_ask": True}) for case in plan.cases],
    })
    assert not summarize_pair(no_clear, arms, mode="postgresql")["gates"]["false_clarify_not_higher"]
    one_clear = plan.model_copy(update={
        "cases": [case.model_copy(update={"should_ask": index != 2}) for index, case in enumerate(plan.cases)],
    })
    report = summarize_pair(one_clear, arms, mode="postgresql")
    assert report["total"]["on"]["false_clarify"]["clear_total"] == 1
    assert report["gates"]["false_clarify_not_higher"]
    arms["on"][2] = arms["on"][2].model_copy(update={"clarification_turns": 0})
    report = summarize_pair(one_clear, arms, mode="postgresql")
    assert report["total"]["on"]["false_clarify"]["upper_bound"] == 1.0
    arms["on"][2] = arms["on"][2].model_copy(update={"new_session": False})
    assert not summarize_pair(plan, arms, mode="postgresql")["pairs"][2]["expected_behavior"]


def test_pair_metadata_and_items_use_strict_schema(paired, tmp_path):
    plan, arms = paired
    path = tmp_path / "pair"
    write_pair(path, plan, arms, mode="test_double")
    item_file = path / "on" / "items.jsonl"
    lines = item_file.read_text().splitlines()
    invalid = json.loads(lines[0])
    invalid["ex"] = 1
    lines[0] = json.dumps(invalid)
    item_file.write_text("\n".join(lines))
    with pytest.raises(ValueError, match="valid boolean"):
        verify_pair(path)
    with pytest.raises(ValueError, match="frozen"):
        arms["on"][0].ex = False


def test_pair_rates_round_to_four_places_and_zero_event_bound_uses_inverse_sample_size(paired):
    plan, arms = paired
    extra_ids = [f"extra-{index}" for index in range(4)]
    plan = plan.model_copy(update={
        "cases": [*plan.cases, *(plan.cases[0].model_copy(update={"id": case_id}) for case_id in extra_ids)],
    })
    for items in arms.values():
        items.extend(items[0].model_copy(update={"id": case_id, "clarification_turns": 0}) for case_id in extra_ids)
    arms["off"][2] = arms["off"][2].model_copy(update={"ex": False})
    total = summarize_pair(plan, arms, mode="test_double")["total"]
    assert total["off"]["turns_observed_mean"] == 0.6429
    assert total["off"]["turns_scored_mean"] == 0.7143
    assert total["off"]["ex_rate"] == 0.9286
    assert total["paired_observed_turn_delta_mean"] == -0.1429
    assert total["paired_scored_turn_delta_mean"] == -0.2143
    assert total["on"]["false_clarify"]["clear_total"] == 7
    assert total["on"]["false_clarify"]["upper_bound"] == 0.4286


def test_postgresql_driver_keeps_arms_paired_and_cleans_seed_rows(paired, runner, tmp_path, monkeypatch):
    plan, arms = paired
    namespace = UUID(int=22)
    customers, customer_rows, orders = runner._plan_fixture(plan, namespace)
    assert set(customers) == set(customer_rows) == {"A", "B"}
    assert set(customers.values()).isdisjoint(customer_rows.values())
    assert len(set(orders.values())) == len(plan.orders)
    assert runner._plan_fixture(plan, UUID(int=23)) != (customers, customer_rows, orders)
    actions = []

    class Admin:
        @contextmanager
        def transaction(self):
            yield

        @contextmanager
        def cursor(self):
            yield self

        def executemany(self, statement, rows):
            actions.append((statement.split("(", 1)[0], rows))

        def execute(self, statement, params=None):
            if statement.startswith("SELECT EXISTS"):
                assert len(params[0]) == 2
                return SimpleNamespace(fetchone=lambda: (False,))
            if statement.startswith("SELECT current_database"):
                return SimpleNamespace(fetchone=lambda: server)
            actions.append((statement.split(" WHERE", 1)[0], params))

    @contextmanager
    def connect_admin(dsn):
        assert dsn == "isolation-only"
        yield Admin()

    server = "olist", "160000"
    monkeypatch.setattr(runner, "uuid4", lambda: namespace)
    monkeypatch.setattr(runner, "isolated_dsn", lambda: ("isolation-only", 55432))
    monkeypatch.setattr(runner, "docker_environment", lambda: {"test": "docker"})
    monkeypatch.setattr(runner, "verify_container", lambda *args: actions.append(("verify", args)))
    monkeypatch.setattr(runner, "_connect_admin", connect_admin)
    monkeypatch.setattr(runner, "role_connections", lambda admin, dsn, roles: dict(zip(roles, ("session", "readonly"))))
    gold = SandboxResult(ok=True)
    monkeypatch.setattr(runner, "_gold", lambda settings, case, orders, customers: gold)

    def run_case(settings, identity, case, customers, accounts, supplied_gold):
        assert supplied_gold is gold
        assert settings.sqlmate_dsn == "readonly"
        assert settings.session_dsn == "session"
        assert not settings.knowledge_enabled and not settings.planning_enabled
        assert settings.llm_seed == 42 and settings.llm_temperature == 0.0 and not settings.llm_enable_thinking
        assert settings.web_sandbox_timeout_ms == 5000 and settings.web_sandbox_max_rows == 1000
        arm = "on" if settings.web_d22_memory_enabled else "off"
        index = plan.cases.index(case)
        actions.append((arm, tuple(accounts.values())))
        return arms[arm][index]

    monkeypatch.setattr(runner, "run_case", run_case)
    path = tmp_path / "postgresql"
    report = runner.run_postgresql(path)
    assert verify_pair(path) == report and report["accepted"]
    assert actions[:3] == [
        ("verify", (55432, {"test": "docker"})),
        ("INSERT INTO public.customers", [(customer_rows[alias], customers[alias]) for alias in plan.users]),
        ("INSERT INTO public.orders", [
            (orders[row.id], customer_rows[row.owner], row.status, row.purchased_at) for row in plan.orders
        ]),
    ]
    assert actions[-2:] == [
        ("DELETE FROM public.orders", (list(orders.values()),)),
        ("DELETE FROM public.customers", (list(customer_rows.values()),)),
    ]
    for index, case in enumerate(plan.cases):
        accounts = tuple(f"mem-{namespace.hex}-{case.id}-{alias}" for alias in plan.users)
        offset = 3 + index * 6
        assert actions[offset] == ("off", accounts)
        assert actions[offset + 3] == ("on", accounts)
    with pytest.raises(ValueError, match="目录已存在"):
        runner.run_postgresql(path)
    for server in (None, ("other", "160000"), ("olist", "150000"), ("olist", "170000")):
        with pytest.raises(runner.VerificationError, match="PostgreSQL 16"):
            runner.run_postgresql(tmp_path / "invalid")


def test_pair_cli_verifies_artifacts_and_rejects_missing_path(paired, tmp_path, monkeypatch, capsys):
    plan, arms = paired
    path = tmp_path / "pair"
    write_pair(path, plan, arms, mode="test_double")
    monkeypatch.setattr(sys, "argv", ["memory_pair", str(path)])
    assert memory_pair.main() == 0
    assert capsys.readouterr().out.strip() == "已复核 10 对，环境 test_double，验收通过 False"
    monkeypatch.setattr(sys, "argv", ["memory_pair", str(path / "missing")])
    with pytest.raises(SystemExit) as exc:
        memory_pair.main()
    assert exc.value.code == 1
    assert capsys.readouterr().err == "Memory 配对产物验证失败\n"


@pytest.mark.parametrize("failure", ["no_answer", "begin_rejected", "resume_rejected", "failed", "truncated"])
def test_case_records_second_session_failures(runner, monkeypatch, failure):
    case = load_plan().cases[2]
    assert case.answer is not None and case.preference is None
    gold = SandboxResult(ok=True, columns=["order_id"], rows=[("a",)], row_count=1)
    outcome = demo_access.DemoOutcome

    class Access:
        def view_preferences(self, token):
            return {}

        def begin_query(self, token, question, session_id, options):
            if question == case.question:
                if failure == "begin_rejected":
                    raise runner.SessionGraphError()
                return outcome("second", "try", pending=SimpleNamespace(slot="time_range"))
            return outcome("first", "first-query", execution=gold)

        def resume_clarification(self, token, session_id, interaction_id, slot, answer):
            assert (session_id, interaction_id, slot, answer) == ("second", "try", "time_range", case.answer)
            assert failure != "no_answer"
            if failure == "resume_rejected":
                raise runner.SessionGraphError()
            execution = SandboxResult(**{**vars(gold), "ok": failure != "failed", "truncated": failure == "truncated"})
            return outcome("second", "try", execution=execution, candidate_ref=2)

    monkeypatch.setattr(runner, "_access", lambda *args: Access())
    ticks = iter((5.0, 5.75))
    monkeypatch.setattr(runner, "perf_counter", lambda: next(ticks))
    if failure == "no_answer":
        case = case.model_copy(update={"answer": None})
    item = runner.run_case(None, SimpleNamespace(issue=str), case, {}, {"A": "a", "B": "b"}, gold)
    assert item.new_session is (failure != "begin_rejected")
    assert item.clarification_turns == (0 if failure == "begin_rejected" else 1)
    assert item.terminal == {
        "no_answer": "pending_clarification",
        "begin_rejected": "query_rejected",
        "resume_rejected": "query_rejected",
        "failed": "execution_failed",
        "truncated": "execution_failed",
    }[failure]
    assert item.ex is False and item.scored_turns == 2
    assert item.elapsed_ms == 750


@pytest.mark.parametrize(
    ("state", "first_execution", "message"),
    [
        ([{}, {"time_range": "rolling_30d"}], SandboxResult(ok=True), "偏好初态不为空"),
        ([{}, {}], None, "首会话未能执行"),
        ([{}, {}], SandboxResult(ok=False), "首会话未能执行"),
        ([{}, {}], SandboxResult(ok=True, truncated=True), "首会话未能执行"),
        ([{}, {}, {}, None], SandboxResult(ok=True), "无法核对"),
        ([{}, {}, None, {}], SandboxResult(ok=True), "无法核对"),
        ([{}, {}, {"time_range": "rolling_30d"}, {}], SandboxResult(ok=True), "存量与冻结状态不一致"),
    ],
)
def test_case_aborts_on_invalid_first_session(runner, monkeypatch, state, first_execution, message):
    case = load_plan().cases[2]
    reads = iter(state)
    access = SimpleNamespace(
        view_preferences=lambda token: next(reads),
        begin_query=lambda *args: demo_access.DemoOutcome("first", "query", execution=first_execution),
    )
    monkeypatch.setattr(runner, "_access", lambda *args: access)
    with pytest.raises(runner.VerificationError, match=message):
        runner.run_case(None, SimpleNamespace(issue=str), case, {}, {"A": "a", "B": "b"}, SandboxResult(ok=True))


@pytest.mark.parametrize("problem", ["failed", "truncated", "count"])
def test_runner_rejects_gold_with_incomplete_execution(runner, monkeypatch, problem):
    case = load_plan().cases[0]
    orders = {order_id: order_id for order_id in case.gold_orders}

    def execute(sql, **kwargs):
        assert kwargs == {
            "dsn": "readonly", "max_rows": 1000, "statement_timeout_ms": 5000,
            "params": {"order_ids": case.gold_orders, "gold_customer": "scoped"},
        }
        return SandboxResult(ok=problem != "failed", truncated=problem == "truncated",
                             row_count=len(orders) - (problem == "count"))

    monkeypatch.setattr(runner, "execute_sql", execute)
    with pytest.raises(runner.VerificationError, match="gold 未完整执行"):
        runner._gold(SimpleNamespace(sqlmate_dsn="readonly"), case, orders, {case.gold_customer: "scoped"})


@pytest.mark.parametrize("result", ["accepted", "rejected", "verified_error", "value_error"])
def test_postgresql_cli_exit_code_and_pool_cleanup(runner, tmp_path, monkeypatch, capsys, result):
    path = tmp_path / "pair"
    closed = []
    monkeypatch.setattr(sys, "argv", ["evaluate_memory_pair", "--output", str(path)])
    monkeypatch.setattr(runner, "close_pools", lambda: closed.append(True))

    def run_postgresql(output):
        assert output == path
        if result == "verified_error":
            raise runner.VerificationError("目标不是隔离库")
        if result == "value_error":
            raise ValueError("private path")
        accepted = result == "accepted"
        return {"pairs": [{}], "accepted": accepted, "gates": {"passed": True, "sample_gate": accepted}}

    monkeypatch.setattr(runner, "run_postgresql", run_postgresql)
    if result in {"verified_error", "value_error"}:
        with pytest.raises(SystemExit) as exc:
            runner.main()
        assert exc.value.code == 1
        stderr = capsys.readouterr().err
        assert stderr == ("目标不是隔离库\n" if result == "verified_error" else "Memory 配对执行失败（ValueError）\n")
    else:
        accepted = result == "accepted"
        assert runner.main() == (0 if accepted else 1)
        stdout = capsys.readouterr().out
        assert stdout.splitlines()[0] == f"Memory 配对 1 对，验收通过 {accepted}，结果在 {path}"
        assert stdout.splitlines()[1:] == ([] if accepted else ["未通过 sample_gate"])
    assert closed == [True]


def test_postgresql_cli_requires_output_directory(runner, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["evaluate_memory_pair"])
    with pytest.raises(SystemExit) as exc:
        runner.main()
    assert exc.value.code == 2
    assert "--output" in capsys.readouterr().err
