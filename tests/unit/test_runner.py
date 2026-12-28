import json
from pathlib import Path

import pytest

from sqlmate.agent.clarify.loop import (
    ClarifyResult,
    ClarifyTurn,
    TERM_CLARIFIED,
    TERM_DEGRADED,
    TERM_NO_CLARIFY,
)
from sqlmate.agent.generate import Generation
from sqlmate.evaluation import records, runner, single_case
from sqlmate.evaluation.results import EvalItem
from sqlmate.evaluation.summary import summarize
from sqlmate.evaluation.artifacts import RunRecorder as RealRunRecorder
from sqlmate.evaluation.adjudication.attribution import UNKNOWN_LABEL, Attribution
from sqlmate.evaluation.dataset.dataset import Ambiguity, EvalSample, SemanticNote
from sqlmate.evaluation.clarify.user_simulator import (
    OUTCOME_MATCHED,
    OUTCOME_UNMAPPED,
    OUTCOME_WRONG_SLOT,
    SimulatorAnswer,
    UserSimulator,
)
from sqlmate.execution.sandbox import SandboxResult
from sqlmate.settings import Settings


class FakeRecorder:
    created_kwargs: dict = {}
    last: "FakeRecorder | None" = None

    def __init__(self, run_dir: Path):
        self.run_dir = run_dir
        self.records: list[dict] = []
        self.summary: dict | None = None
        self.failed: BaseException | None = None

    @classmethod
    def create(cls, **kwargs):
        cls.created_kwargs = kwargs
        cls.last = cls(Path("/tmp/fake-run"))
        return cls.last

    def record_item(self, record: dict) -> None:
        self.records.append(record)

    def finish(self, summary: dict) -> None:
        self.summary = summary

    def fail(self, exc: BaseException) -> None:
        self.failed = exc


def _patch_pipeline(monkeypatch) -> None:
    FakeRecorder.created_kwargs = {}
    FakeRecorder.last = None
    monkeypatch.setattr(
        runner,
        "get_settings",
        lambda: Settings(
            _env_file=None, llm_model="test-model", save_artifacts=True
        ),
    )
    monkeypatch.setattr(runner, "create_chat_model", lambda **_: object())
    monkeypatch.setattr(
        single_case,
        "generate_sql",
        lambda question, model, customer_unique_id=None, business_semantics=False: Generation(
            sql="SELECT 1",
            raw="SELECT 1",
            latency_s=0.01,
            tokens={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        ),
    )
    monkeypatch.setattr(
        single_case,
        "execute_sql",
        lambda sql: SandboxResult(ok=True, columns=["n"], rows=[(1,)], row_count=1),
    )
    monkeypatch.setattr(runner, "RunRecorder", FakeRecorder)


def _write_dataset(tmp_path: Path, splits: tuple[str, ...]) -> Path:
    samples = [
        {
            "id": f"clear_{index:03d}",
            "question": "订单数",
            "gold_sql": "SELECT 1",
            "category": "clear",
            "difficulty": "simple",
            "tables": [],
            "operators": [],
            "split": split,
        }
        for index, split in enumerate(splits, start=1)
    ]
    path = tmp_path / "gold.json"
    path.write_text(json.dumps(samples, ensure_ascii=False), encoding="utf-8")
    return path


def test_evaluate_file_forwards_split_and_artifact_options(monkeypatch, tmp_path):
    _patch_pipeline(monkeypatch)
    path = _write_dataset(tmp_path, splits=("dev", "dev"))
    created: list[Path] = []

    results = runner.evaluate_file(
        path,
        limit=2,
        stage="m1",
        save=True,
        run_dir="/tmp/custom-run",
        on_run_created=created.append,
    )

    assert len(results) == 2
    assert [result.split for result in results] == ["dev", "dev"]

    kwargs = FakeRecorder.created_kwargs
    assert kwargs["split"] == "dev"
    assert kwargs["stage"] == "m1"
    assert kwargs["limit"] == 2
    assert kwargs["run_dir"] == "/tmp/custom-run"
    assert kwargs["business_semantics"] is False

    assert created == [Path("/tmp/fake-run")]
    assert FakeRecorder.last is not None
    assert len(FakeRecorder.last.records) == 2
    assert FakeRecorder.last.summary["total"] == 2


def test_evaluate_file_forwards_business_semantics(monkeypatch, tmp_path):
    _patch_pipeline(monkeypatch)
    flags: list[bool] = []

    def fake_generate(
        question, model, customer_unique_id=None, business_semantics=False
    ):
        flags.append(business_semantics)
        return Generation(sql="SELECT 1", raw="SELECT 1", latency_s=0.01)

    monkeypatch.setattr(single_case, "generate_sql", fake_generate)
    path = _write_dataset(tmp_path, splits=("dev", "dev"))

    runner.evaluate_file(
        path, split="dev", stage="m1", save=True, business_semantics=True
    )

    assert FakeRecorder.created_kwargs["business_semantics"] is True
    assert flags == [True, True]


def test_evaluate_file_forwards_repair_to_single_case(monkeypatch, tmp_path):
    _patch_pipeline(monkeypatch)
    captured: dict = {}

    def fake_evaluate_one(sample, gold_cache, model, **kwargs):
        captured.update(kwargs)
        return EvalItem(
            id=sample.id,
            question=sample.question,
            gold_sql=sample.gold_sql,
            category=sample.category,
            split=sample.split,
            predicted_sql="SELECT 1",
            execution_ok=True,
            ex=True,
            latency_s=0.01,
            raw_output="SELECT 1",
            result_hash="x",
        )

    monkeypatch.setattr(runner, "evaluate_one", fake_evaluate_one)
    path = _write_dataset(tmp_path, splits=("dev",))

    runner.evaluate_file(path, split="dev", save=False, repair=True, max_repairs=3)

    assert captured["repair"] is True
    assert captured["max_repairs"] == 3


def test_evaluate_file_allows_clarify_repair_combo(monkeypatch, tmp_path):
    """G5 后放开组合：clarify + repair 同开时在澄清终态后追加 M3 修复。"""
    _patch_pipeline(monkeypatch)
    path = _write_dataset(tmp_path, splits=("dev",))

    captured: dict = {}
    monkeypatch.setattr(
        "sqlmate.evaluation.clarify.clarify_eval.evaluate_one_clarified",
        _fake_clarified_factory(captured),
    )

    repair_calls: list[dict] = []

    def spy(
        item,
        sample,
        gold_cache,
        pred_cache,
        model,
        *,
        customer_unique_id,
        business_semantics,
        max_repairs,
    ):
        repair_calls.append(
            {
                "id": sample.id,
                "max_repairs": max_repairs,
                "business_semantics": business_semantics,
                "final_turn_before": item.final_turn,
                "clarify_meta_applied": item.max_turns is not None,
            }
        )
        return item

    monkeypatch.setattr("sqlmate.evaluation.runner.repair_after_clarify", spy)

    results = runner.evaluate_file(
        path, split="dev", save=False, clarify=True, repair=True, max_repairs=1
    )

    assert len(results) == 1
    assert repair_calls == [
        {
            "id": "clear_001",
            "max_repairs": 1,
            "business_semantics": False,
            "final_turn_before": 2,
            # 顺序保证：先写 M2 元数据，再做 M3 修复，两者互不覆盖
            "clarify_meta_applied": True,
        }
    ]


def test_evaluate_file_filters_by_split(monkeypatch, tmp_path):
    _patch_pipeline(monkeypatch)
    path = _write_dataset(tmp_path, splits=("dev", "test", "dev"))

    results = runner.evaluate_file(path, split="dev", save=True)

    assert [result.split for result in results] == ["dev", "dev"]
    assert FakeRecorder.created_kwargs["split"] == "dev"


def test_evaluate_file_rejects_unknown_split(monkeypatch, tmp_path):
    _patch_pipeline(monkeypatch)
    path = _write_dataset(tmp_path, splits=("dev",))

    with pytest.raises(ValueError, match="未知 split"):
        runner.evaluate_file(path, split="staging", save=False)


def test_evaluate_file_rejects_empty_split(monkeypatch, tmp_path):
    _patch_pipeline(monkeypatch)
    path = _write_dataset(tmp_path, splits=("test",))

    with pytest.raises(ValueError, match="没有 split=dev"):
        runner.evaluate_file(path, split="dev", save=False)


def test_evaluate_file_rejects_sealed_test_without_split(monkeypatch, tmp_path):
    _patch_pipeline(monkeypatch)
    path = _write_dataset(tmp_path, splits=("dev", "test"))

    with pytest.raises(ValueError, match="封存的 test"):
        runner.evaluate_file(path, save=False)


def test_evaluate_file_skips_recorder_when_save_false(monkeypatch, tmp_path):
    _patch_pipeline(monkeypatch)
    path = _write_dataset(tmp_path, splits=("dev",))

    results = runner.evaluate_file(path, save=False)

    assert len(results) == 1
    assert FakeRecorder.created_kwargs == {}
    assert FakeRecorder.last is None


def _sample(gold_sql: str = "SELECT count(*) FROM orders") -> EvalSample:
    return EvalSample(
        id="clear_001",
        question="订单数",
        gold_sql=gold_sql,
        category="clear",
    )


def _generation(sql: str, latency_s: float = 0.01) -> Generation:
    return Generation(
        sql=sql,
        raw=sql,
        latency_s=latency_s,
        tokens={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
    )


def _patch_repair(
    monkeypatch,
    first_sql: str,
    repair_sqls: list[str],
    execute_map: dict[str, SandboxResult],
) -> list[dict]:
    calls: list[dict] = []
    remaining = list(repair_sqls)
    monkeypatch.setattr(
        single_case,
        "generate_sql",
        lambda question, model=None, customer_unique_id=None, business_semantics=False: _generation(
            first_sql
        ),
    )

    def fake_repair(
        question,
        model=None,
        customer_unique_id=None,
        *,
        business_semantics=False,
        failed_sql,
        error_code,
        error_message,
    ):
        calls.append(
            {
                "failed_sql": failed_sql,
                "error_code": error_code,
                "error_message": error_message,
            }
        )
        return _generation(remaining.pop(0), 0.02)

    monkeypatch.setattr(single_case, "repair_sql", fake_repair)
    monkeypatch.setattr(single_case, "execute_sql", lambda sql: execute_map[sql])
    return calls


def test_evaluate_one_forwards_customer_identity(monkeypatch):
    identities: list[str | None] = []

    def fake_generate(question, model, customer_unique_id=None, business_semantics=False):
        identities.append(customer_unique_id)
        return Generation(sql="SELECT 1", raw="SELECT 1", latency_s=0.01)

    monkeypatch.setattr(single_case, "generate_sql", fake_generate)
    monkeypatch.setattr(
        single_case,
        "execute_sql",
        lambda sql: SandboxResult(ok=True, columns=["n"], rows=[(1,)], row_count=1),
    )

    customer_sample = EvalSample(
        id="clear_001",
        question="我的订单数",
        gold_sql="SELECT 1",
        category="clear",
        scope="customer",
        customer_unique_id="abc123",
    )
    single_case.evaluate_one(customer_sample, {}, model=object())
    single_case.evaluate_one(_sample(), {}, model=object())

    assert identities == ["abc123", None]


def test_evaluate_one_forwards_business_semantics(monkeypatch):
    flags: list[bool] = []

    def fake_generate(
        question, model, customer_unique_id=None, business_semantics=False
    ):
        flags.append(business_semantics)
        return Generation(sql="SELECT 1", raw="SELECT 1", latency_s=0.01)

    monkeypatch.setattr(single_case, "generate_sql", fake_generate)
    monkeypatch.setattr(
        single_case,
        "execute_sql",
        lambda sql: SandboxResult(ok=True, columns=["n"], rows=[(1,)], row_count=1),
    )

    single_case.evaluate_one(_sample(), {}, model=object(), business_semantics=True)
    single_case.evaluate_one(_sample(), {}, model=object())

    assert flags == [True, False]


def test_evaluate_one_attributes_semantic_failure(monkeypatch):
    monkeypatch.setattr(
        single_case,
        "generate_sql",
        lambda question, model, customer_unique_id=None, business_semantics=False: Generation(
            sql="SELECT count(*) FROM customers", raw="SELECT count(*) FROM customers", latency_s=0.01
        ),
    )

    def fake_execute(sql: str) -> SandboxResult:
        rows = [(2,)] if "customers" in sql.lower() else [(1,)]
        return SandboxResult(ok=True, columns=["n"], rows=rows, row_count=1)

    monkeypatch.setattr(single_case, "execute_sql", fake_execute)

    sample = _sample()
    result = single_case.evaluate_one(sample, {}, model=object())

    assert result.failure_type == "semantic"
    assert result.attribution is not None
    assert result.attribution.label == "wrong_table"
    assert result.attempts[0]["attribution"]["label"] == "wrong_table"
    assert result.attempts[0]["attribution"]["failure_type"] == "semantic"

    record = records._to_record(1, sample, result)
    assert result.attempts[0]["attempt"] == 1
    assert record["first_attempt"] == result.attempts[0]
    assert record["attribution"] == result.attempts[0]["attribution"]
    assert record["final"]["failure_type"] == "semantic"
    assert record["attribution"]["label"] == "wrong_table"
    assert record["attribution"]["source"] == "rule"


def test_evaluate_one_attributes_execution_error(monkeypatch):
    monkeypatch.setattr(
        single_case,
        "generate_sql",
        lambda question, model, customer_unique_id=None, business_semantics=False: Generation(
            sql="SELECT nope FROM orders", raw="SELECT nope FROM orders", latency_s=0.01
        ),
    )
    monkeypatch.setattr(
        single_case,
        "execute_sql",
        lambda sql: SandboxResult(
            ok=False, error_code="column_not_found", error_message='column "nope" does not exist'
        ),
    )

    result = single_case.evaluate_one(_sample(), {}, model=object())

    assert result.failure_type == "execution"
    assert result.execution_ok is False
    assert result.attribution is not None
    assert result.attribution.label == "column_not_found"
    assert result.attribution.source == "sandbox"
    assert result.attribution.detail == 'column "nope" does not exist'
    assert result.attempts[0]["ex"] is False
    assert result.attempts[0]["attempt"] == 1
    assert result.attempts[0]["attribution"]["label"] == "column_not_found"


def test_evaluate_one_repair_adopts_executable_sql(monkeypatch):
    execute_map = {
        "SELECT count(*) FROM orders": SandboxResult(
            ok=True, columns=["n"], rows=[(1,)], row_count=1
        ),
        "SELECT bad": SandboxResult(
            ok=False, error_code="column_not_found", error_message='column "bad" does not exist'
        ),
    }
    calls = _patch_repair(
        monkeypatch, "SELECT bad", ["SELECT count(*) FROM orders"], execute_map
    )

    result = single_case.evaluate_one(_sample(), {}, model=object(), repair=True)

    assert result.execution_ok is True
    assert result.ex is True
    assert result.predicted_sql == "SELECT count(*) FROM orders"
    assert result.final_turn == 2
    assert len(result.attempts) == 2
    assert result.attempts[0]["ex"] is False
    assert result.attempts[0]["error_code"] == "column_not_found"
    assert result.attempts[1]["ex"] is True
    assert calls[0]["failed_sql"] == "SELECT bad"
    assert calls[0]["error_code"] == "column_not_found"


def test_evaluate_one_repair_stops_on_repeated_sql_and_falls_back(monkeypatch):
    execute_map = {
        "SELECT count(*) FROM orders": SandboxResult(
            ok=True, columns=["n"], rows=[(1,)], row_count=1
        ),
        "SELECT bad": SandboxResult(ok=False, error_code="column_not_found"),
    }
    calls = _patch_repair(monkeypatch, "SELECT bad", ["SELECT bad"], execute_map)

    result = single_case.evaluate_one(_sample(), {}, model=object(), repair=True)

    assert result.execution_ok is False
    assert result.final_turn == 1
    assert result.predicted_sql == "SELECT bad"
    assert len(result.attempts) == 2
    assert result.attempts[1]["error_code"] == "repeated_sql"
    assert result.attempts[1]["execution_ok"] is False
    assert len(calls) == 1


def test_evaluate_one_repair_stops_at_max_repairs_and_falls_back(monkeypatch):
    execute_map = {
        "SELECT count(*) FROM orders": SandboxResult(
            ok=True, columns=["n"], rows=[(1,)], row_count=1
        ),
        "SELECT bad": SandboxResult(ok=False, error_code="column_not_found"),
        "SELECT bad2": SandboxResult(ok=False, error_code="column_not_found"),
    }
    calls = _patch_repair(monkeypatch, "SELECT bad", ["SELECT bad2"], execute_map)

    result = single_case.evaluate_one(
        _sample(), {}, model=object(), repair=True, max_repairs=1
    )

    assert result.execution_ok is False
    assert result.final_turn == 1
    assert result.predicted_sql == "SELECT bad"
    assert len(result.attempts) == 2
    assert result.attempts[1]["error_code"] == "column_not_found"
    assert len(calls) == 1


def test_evaluate_one_repair_stops_on_generation_error_and_falls_back(monkeypatch):
    monkeypatch.setattr(
        single_case,
        "generate_sql",
        lambda question, model=None, customer_unique_id=None, business_semantics=False: _generation(
            "SELECT bad"
        ),
    )

    def boom(*args, **kwargs):
        raise RuntimeError("model down")

    monkeypatch.setattr(single_case, "repair_sql", boom)
    monkeypatch.setattr(
        single_case,
        "execute_sql",
        lambda sql: SandboxResult(ok=False, error_code="column_not_found"),
    )

    result = single_case.evaluate_one(_sample(), {}, model=object(), repair=True)

    assert result.execution_ok is False
    assert result.final_turn == 1
    assert result.predicted_sql == "SELECT bad"
    assert len(result.attempts) == 2
    assert result.attempts[1]["error_code"].startswith("llm_error:")
    assert "RuntimeError" in result.attempts[1]["error_code"]


def test_evaluate_one_repair_does_not_use_ex_for_termination_or_selection(monkeypatch):
    execute_map = {
        "SELECT count(*) FROM orders": SandboxResult(
            ok=True, columns=["n"], rows=[(1,)], row_count=1
        ),
        "SELECT count(*) FROM customers": SandboxResult(
            ok=True, columns=["n"], rows=[(2,)], row_count=1
        ),
        "SELECT bad": SandboxResult(ok=False, error_code="column_not_found"),
    }
    calls = _patch_repair(
        monkeypatch, "SELECT bad", ["SELECT count(*) FROM customers"], execute_map
    )

    result = single_case.evaluate_one(_sample(), {}, model=object(), repair=True)

    assert result.execution_ok is True
    assert result.ex is False
    assert result.final_turn == 2
    assert len(result.attempts) == 2
    assert len(calls) == 1


def test_evaluate_one_repair_does_not_trigger_for_non_execution_failures(monkeypatch):
    repair_calls: list[int] = []
    monkeypatch.setattr(single_case, "repair_sql", lambda *args, **kwargs: repair_calls.append(1))

    def generate_raises(*args, **kwargs):
        raise RuntimeError("generation failed")

    monkeypatch.setattr(single_case, "generate_sql", generate_raises)
    monkeypatch.setattr(
        single_case,
        "execute_sql",
        lambda sql: SandboxResult(
            ok=True,
            columns=["n"],
            rows=[(2,) if "customers" in sql else (1,)],
            row_count=1,
        ),
    )
    generation_result = single_case.evaluate_one(_sample(), {}, model=object(), repair=True)
    assert generation_result.failure_type == "generation"
    assert repair_calls == []

    monkeypatch.setattr(
        single_case,
        "generate_sql",
        lambda question, model=None, customer_unique_id=None, business_semantics=False: _generation(
            "SELECT count(*) FROM customers"
        ),
    )
    semantic_result = single_case.evaluate_one(_sample(), {}, model=object(), repair=True)
    assert semantic_result.failure_type == "semantic"
    assert repair_calls == []


# --- M3 repair 轨迹落盘：停止原因 / 错误转移 / 分层成本 ---------------------


def _repair_ok_map() -> dict[str, SandboxResult]:
    return {
        "SELECT count(*) FROM orders": SandboxResult(
            ok=True, columns=["n"], rows=[(1,)], row_count=1
        ),
        "SELECT bad": SandboxResult(
            ok=False, error_code="column_not_found", error_message='column "bad" does not exist'
        ),
    }


def test_evaluate_one_repair_records_recovered_meta_and_error_transition(monkeypatch):
    calls = _patch_repair(
        monkeypatch, "SELECT bad", ["SELECT count(*) FROM orders"], _repair_ok_map()
    )

    result = single_case.evaluate_one(_sample(), {}, model=object(), repair=True)

    repair = result.repair
    assert repair is not None
    assert repair["triggered"] is True
    assert repair["repair_count"] == 1
    assert repair["stop_reason"] == "recovered"
    assert repair["initial_error_code"] == "column_not_found"
    assert repair["recovered"] is True
    assert repair["ex_repaired"] is True
    # 错误码转移直接读 attempts：首轮失败 → 修复轮成功（无错误码）
    assert [a["error_code"] for a in result.attempts] == ["column_not_found", None]
    assert [a["ex"] for a in result.attempts] == [False, True]
    assert len(calls) == 1


def test_evaluate_one_repair_records_repeated_sql_meta(monkeypatch):
    _patch_repair(monkeypatch, "SELECT bad", ["SELECT bad"], _repair_ok_map())

    result = single_case.evaluate_one(_sample(), {}, model=object(), repair=True)

    assert result.repair["triggered"] is True
    assert result.repair["repair_count"] == 1
    assert result.repair["stop_reason"] == "repeated_sql"
    assert result.repair["initial_error_code"] == "column_not_found"
    assert result.repair["recovered"] is False
    assert result.repair["ex_repaired"] is False
    assert result.final_turn == 1


def test_evaluate_one_repair_records_max_repairs_meta(monkeypatch):
    execute_map = {
        **_repair_ok_map(),
        "SELECT bad2": SandboxResult(ok=False, error_code="table_not_found"),
    }
    _patch_repair(monkeypatch, "SELECT bad", ["SELECT bad2"], execute_map)

    result = single_case.evaluate_one(
        _sample(), {}, model=object(), repair=True, max_repairs=1
    )

    assert result.repair["triggered"] is True
    assert result.repair["repair_count"] == 1
    assert result.repair["stop_reason"] == "max_repairs"
    assert result.repair["recovered"] is False
    assert result.final_turn == 1
    # 首轮错误 → 修复轮错误，转移被 attempts 记录
    assert [a["error_code"] for a in result.attempts] == [
        "column_not_found",
        "table_not_found",
    ]


def test_evaluate_one_repair_records_generation_error_meta(monkeypatch):
    monkeypatch.setattr(
        single_case,
        "generate_sql",
        lambda question, model=None, customer_unique_id=None, business_semantics=False: _generation(
            "SELECT bad"
        ),
    )

    def boom(*args, **kwargs):
        raise RuntimeError("model down")

    monkeypatch.setattr(single_case, "repair_sql", boom)
    monkeypatch.setattr(
        single_case, "execute_sql", lambda sql: SandboxResult(ok=False, error_code="column_not_found")
    )

    result = single_case.evaluate_one(_sample(), {}, model=object(), repair=True)

    assert result.repair["triggered"] is True
    assert result.repair["repair_count"] == 1
    assert result.repair["stop_reason"] == "generation_error"
    assert result.repair["initial_error_code"] == "column_not_found"
    assert result.repair["recovered"] is False
    assert result.attempts[1]["error_code"].startswith("llm_error:")


def test_evaluate_one_repair_records_multi_round_transition_and_cost(monkeypatch):
    execute_map = {
        **_repair_ok_map(),
        "SELECT bad2": SandboxResult(ok=False, error_code="table_not_found"),
    }
    _patch_repair(
        monkeypatch,
        "SELECT bad",
        ["SELECT bad2", "SELECT count(*) FROM orders"],
        execute_map,
    )

    result = single_case.evaluate_one(_sample(), {}, model=object(), repair=True)

    assert result.repair["stop_reason"] == "recovered"
    assert result.repair["repair_count"] == 2
    assert result.final_turn == 3
    assert [a["error_code"] for a in result.attempts] == [
        "column_not_found",
        "table_not_found",
        None,
    ]
    # 分层成本：首轮 + 两轮修复 = 总成本；顶层 latency/tokens 是各轮之和
    cost = result.repair
    assert cost["tokens"]["first"] == {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}
    assert cost["tokens"]["repair"] == {"input_tokens": 2, "output_tokens": 2, "total_tokens": 4}
    assert cost["tokens"]["total"] == {"input_tokens": 3, "output_tokens": 3, "total_tokens": 6}
    assert cost["latency_s"]["first"] == pytest.approx(0.01)
    assert cost["latency_s"]["repair"] == pytest.approx(0.04)
    assert cost["latency_s"]["total"] == pytest.approx(0.05)
    assert result.latency_s == pytest.approx(0.05)
    assert result.tokens == {"input_tokens": 3, "output_tokens": 3, "total_tokens": 6}


def test_evaluate_one_repair_not_triggered_when_first_execution_ok(monkeypatch):
    monkeypatch.setattr(
        single_case,
        "generate_sql",
        lambda question, model=None, customer_unique_id=None, business_semantics=False: _generation(
            "SELECT count(*) FROM orders"
        ),
    )
    monkeypatch.setattr(
        single_case,
        "execute_sql",
        lambda sql: SandboxResult(ok=True, columns=["n"], rows=[(1,)], row_count=1),
    )

    result = single_case.evaluate_one(_sample(), {}, model=object(), repair=True)

    assert result.repair is not None
    assert result.repair["triggered"] is False
    assert result.repair["repair_count"] == 0
    assert result.repair["stop_reason"] == "not_triggered"
    assert result.repair["recovered"] is False
    assert len(result.attempts) == 1


def test_evaluate_one_repair_disabled_leaves_no_trace(monkeypatch):
    calls = _patch_repair(
        monkeypatch, "SELECT bad", ["SELECT count(*) FROM orders"], _repair_ok_map()
    )

    result = single_case.evaluate_one(_sample(), {}, model=object(), repair=False)

    assert result.repair is None
    assert result.final_turn == 1
    assert len(result.attempts) == 1
    assert calls == []


def test_item_from_record_roundtrips_repair_trace_and_total_cost(monkeypatch):
    execute_map = {
        **_repair_ok_map(),
        "SELECT bad2": SandboxResult(ok=False, error_code="table_not_found"),
    }
    _patch_repair(
        monkeypatch,
        "SELECT bad",
        ["SELECT bad2", "SELECT count(*) FROM orders"],
        execute_map,
    )
    sample = _sample()
    item = single_case.evaluate_one(sample, {}, model=object(), repair=True)

    record = records._to_record(1, sample, item)
    restored = records.item_from_record(record)

    assert record["repair"] == item.repair
    assert restored.repair == item.repair
    assert restored.final_turn == item.final_turn == 3
    assert restored.attempts == item.attempts
    assert restored.latency_s == item.latency_s
    assert restored.tokens == item.tokens
    assert restored.execution_ok is True
    assert restored.ex is True
    # 续跑汇总 == 一次性汇总：item_from_record 不得改变任何汇总字段
    assert summarize([item]) == summarize([restored])


def test_evaluate_one_repair_does_not_leak_gold_into_repair_generation(monkeypatch):
    calls = _patch_repair(
        monkeypatch, "SELECT bad", ["SELECT count(*) FROM orders"], _repair_ok_map()
    )

    sample = _sample()
    result = single_case.evaluate_one(sample, {}, model=object(), repair=True)
    record = records._to_record(1, sample, result)

    # 修复生成只收到 failed_sql / error_code / error_message，不含 gold / expected_error / 归因
    assert set(calls[0].keys()) == {"failed_sql", "error_code", "error_message"}
    assert sample.gold_sql not in calls[0].values()
    # repair 轨迹块只含协议冻结字段，无 gold / expected_error / compare 原因
    assert set(record["repair"].keys()) == {
        "triggered",
        "repair_count",
        "stop_reason",
        "initial_error_code",
        "recovered",
        "ex_repaired",
        "tokens",
        "latency_s",
    }


def test_evaluate_one_attributes_gold_error(monkeypatch):
    monkeypatch.setattr(
        single_case,
        "generate_sql",
        lambda question, model, customer_unique_id=None, business_semantics=False: Generation(
            sql="SELECT count(*) FROM orders", raw="SELECT count(*) FROM orders", latency_s=0.01
        ),
    )

    def fake_execute(sql: str) -> SandboxResult:
        if "customers" in sql.lower():
            return SandboxResult(
                ok=False, error_code="syntax_error", error_message="bad gold"
            )
        return SandboxResult(ok=True, columns=["n"], rows=[(1,)], row_count=1)

    monkeypatch.setattr(single_case, "execute_sql", fake_execute)

    result = single_case.evaluate_one(
        _sample("SELECT count(*) FROM customers"), {}, model=object()
    )

    assert result.failure_type == "gold"
    assert result.attribution is not None
    assert result.attribution.label == "gold_error: syntax_error"
    assert result.attribution.detail == "bad gold"
    assert result.attempts[0]["attempt"] == 1


def test_evaluate_one_records_generation_error_attempt(monkeypatch):
    _patch_pipeline(monkeypatch)
    def fake_generate(
        question: str,
        model: object,
        customer_unique_id: str | None = None,
        business_semantics: bool = False,
    ) -> Generation:
        raise RuntimeError("gateway down")

    monkeypatch.setattr(single_case, "generate_sql", fake_generate)

    sample = _sample()
    result = single_case.evaluate_one(sample, {}, model=object())

    assert result.failure_type == "generation"
    assert result.execution_ok is False
    assert result.raw_output == ""
    assert result.raw_truncated is False
    assert summarize([result])["execution_ok"] == 0
    assert summarize([result])["ambiguous_intent_hits"] == 0
    assert len(result.attempts) == 1
    attempt = result.attempts[0]
    assert attempt["attempt"] == 1
    assert attempt["error_code"] == "llm_error: RuntimeError"
    assert attempt["execution_ok"] is False
    assert attempt["ex"] is False
    assert attempt["attribution"]["failure_type"] == "generation"

    record = records._to_record(1, sample, result)
    assert record["final"]["attempt_count"] == 1
    assert record["first_attempt"] == attempt


def test_evaluate_one_exact_match_has_no_attribution(monkeypatch):
    monkeypatch.setattr(
        single_case,
        "generate_sql",
        lambda question, model, customer_unique_id=None, business_semantics=False: Generation(
            sql="SELECT count(*) FROM orders", raw="SELECT count(*) FROM orders", latency_s=0.01
        ),
    )
    monkeypatch.setattr(
        single_case,
        "execute_sql",
        lambda sql: SandboxResult(ok=True, columns=["n"], rows=[(1,)], row_count=1),
    )

    result = single_case.evaluate_one(_sample(), {}, model=object())

    assert result.ex is True
    assert result.failure_type is None
    assert result.attribution is None
    assert result.attempts[0]["attempt"] == 1
    assert result.attempts[0]["attribution"] is None


def test_evaluate_one_keeps_raw_output_at_truncation_boundary(monkeypatch):
    raw = "x" * records.MAX_RAW_CHARS
    monkeypatch.setattr(
        single_case,
        "generate_sql",
        lambda question, model, customer_unique_id=None, business_semantics=False: Generation(
            sql="SELECT 1", raw=raw, latency_s=0.01
        ),
    )
    monkeypatch.setattr(
        single_case,
        "execute_sql",
        lambda sql: SandboxResult(ok=True, columns=["n"], rows=[(1,)], row_count=1),
    )

    result = single_case.evaluate_one(_sample(), {}, model=object())

    assert result.raw_truncated is False


def test_evaluate_file_marks_recorder_failed_on_exception(monkeypatch, tmp_path):
    class BoomRecorder(FakeRecorder):
        def record_item(self, record):
            raise RuntimeError("boom")

    _patch_pipeline(monkeypatch)
    monkeypatch.setattr(runner, "RunRecorder", BoomRecorder)
    path = _write_dataset(tmp_path, splits=("dev",))

    with pytest.raises(RuntimeError, match="boom"):
        runner.evaluate_file(path, split="dev", save=True)

    assert BoomRecorder.last is not None
    assert isinstance(BoomRecorder.last.failed, RuntimeError)


def test_cached_execute_reuses_cached_result(monkeypatch):
    calls: list[str] = []
    cached = SandboxResult(ok=True, columns=["n"], rows=[(1,)], row_count=1)

    def fake_execute(sql: str) -> SandboxResult:
        calls.append(sql)
        return cached

    monkeypatch.setattr(single_case, "execute_sql", fake_execute)
    cache: dict[str, SandboxResult] = {}

    first = single_case._cached_execute(cache, "SELECT 1")
    second = single_case._cached_execute(cache, "SELECT 1")

    assert first is cached
    assert second is cached
    assert calls == ["SELECT 1"]
    assert cache == {"SELECT 1": cached}


def _item(failure_type: str | None = None, label: str | None = None) -> EvalItem:
    return EvalItem(
        id="case",
        question="问题",
        gold_sql="SELECT 1",
        failure_type=failure_type,
        attribution=Attribution(label=label) if label else None,
    )


def test_summarize_aggregates_failure_types_and_attribution():
    results = [
        _item(),
        _item("execution", "column_not_found"),
        _item("semantic", "wrong_table"),
        _item("semantic", "wrong_table"),
        _item("semantic", UNKNOWN_LABEL),
    ]

    summary = summarize(results)

    assert summary["failure_types"] == {"execution": 1, "semantic": 3}
    assert summary["final_failure_types"] == {"execution": 1, "semantic": 3}
    assert summary["semantic_failures"] == 3
    assert summary["attributed_semantic_failures"] == 2
    assert summary["unknown_semantic"] == 1
    assert summary["semantic_errors"] == {"wrong_table": 2, UNKNOWN_LABEL: 1}
    assert summary["attribution"] == {
        "column_not_found": 1,
        "wrong_table": 2,
        UNKNOWN_LABEL: 1,
    }


def _attempt_record(
    number: int,
    *,
    ex: bool,
    failure_type: str | None = None,
    label: str | None = None,
    error_code: str | None = None,
) -> dict:
    attribution = None
    if failure_type and label:
        attribution = {
            "label": label,
            "failure_type": failure_type,
            "source": "rule",
            "detail": "",
            "evidence": {},
        }
    return {
        "attempt": number,
        "sql": "SELECT 1",
        "execution_ok": error_code is None,
        "ex": ex,
        "error_code": error_code,
        "attribution": attribution,
    }


def test_build_attempt_uses_given_attempt_number():
    attempt = records.build_attempt(2, "SELECT 1", "SELECT 1", None, False, 0.1)

    assert attempt["attempt"] == 2


def test_to_record_attribution_comes_from_first_attempt():
    result = EvalItem(
        id="case",
        question="问题",
        gold_sql="SELECT 1",
        attribution=Attribution(label="wrong_table", failure_type="semantic"),
        attempts=[
            _attempt_record(1, ex=False, failure_type="semantic", label="wrong_filter")
        ],
    )

    record = records._to_record(1, _sample(), result)

    assert record["attribution"]["label"] == "wrong_filter"
    assert record["first_attempt"] == result.attempts[0]


def test_to_record_counts_all_attempts():
    result = EvalItem(
        id="case",
        question="问题",
        gold_sql="SELECT 1",
        attempts=[
            _attempt_record(1, ex=False, failure_type="semantic", label="wrong_table"),
            _attempt_record(2, ex=True),
        ],
    )

    record = records._to_record(1, _sample(), result)

    assert record["final"]["attempt_count"] == 2
    assert [attempt["attempt"] for attempt in record["attempts"]] == [1, 2]


def test_to_record_includes_gold_semantics():
    sample = EvalSample(
        id="clear_001",
        question="问题",
        gold_sql="SELECT 1",
        semantics=(SemanticNote(dimension="amount_basis", assumption="不含运费"),),
        notes="易错点",
    )

    record = records._to_record(
        1,
        sample,
        EvalItem(id="clear_001", question="问题", gold_sql="SELECT 1"),
    )

    assert record["sample"]["semantics"] == [
        {"dimension": "amount_basis", "assumption": "不含运费"}
    ]
    assert record["sample"]["notes"] == "易错点"


def test_to_record_includes_scope():
    sample = EvalSample(
        id="clear_001",
        question="问题",
        gold_sql="SELECT 1",
        scope="customer",
        customer_unique_id="abc123",
    )

    record = records._to_record(
        1,
        sample,
        EvalItem(id="clear_001", question="问题", gold_sql="SELECT 1"),
    )

    assert record["sample"]["scope"] == "customer"
    assert record["sample"]["customer_unique_id"] == "abc123"


def test_evaluate_one_copies_expected_error(monkeypatch):
    monkeypatch.setattr(
        single_case,
        "generate_sql",
        lambda question, model, customer_unique_id=None, business_semantics=False: Generation(sql="SELECT 1", raw="SELECT 1", latency_s=0.01),
    )
    monkeypatch.setattr(
        single_case,
        "execute_sql",
        lambda sql: SandboxResult(
            ok=False, error_code="column_not_found", error_message="missing"
        ),
    )
    sample = EvalSample(
        id="edge_001",
        question="问题",
        gold_sql="SELECT 1",
        category="edge",
        expected_error="column_not_found",
    )

    result = single_case.evaluate_one(sample, {}, model=object())

    assert result.expected_error == "column_not_found"
    assert result.error_code == "column_not_found"


def test_to_record_includes_expected_error_hit():
    sample = EvalSample(
        id="edge_001",
        question="问题",
        gold_sql="SELECT 1",
        category="edge",
        expected_error="column_not_found",
    )
    result = EvalItem(
        id="edge_001",
        question="问题",
        gold_sql="SELECT 1",
        error_code="column_not_found",
    )

    record = records._to_record(1, sample, result)
    assert record["sample"]["expected_error"] == "column_not_found"
    assert record["final"]["expected_error_hit"] is True

    result.error_code = "syntax_error"
    record = records._to_record(1, sample, result)
    assert record["final"]["expected_error_hit"] is False

    clear_sample = _sample()
    clear_result = EvalItem(
        id="clear_001", question="问题", gold_sql="SELECT 1", error_code="syntax_error"
    )
    record = records._to_record(1, clear_sample, clear_result)
    assert record["sample"]["expected_error"] is None
    assert record["final"]["expected_error_hit"] is None


def test_summarize_reports_expected_error_and_attribution_slices():
    hit = EvalItem(
        id="edge_1",
        question="问题",
        gold_sql="SELECT 1",
        category="edge",
        operators=("count",),
        expected_error="column_not_found",
        error_code="column_not_found",
        failure_type="execution",
        attempts=[
            _attempt_record(
                1,
                ex=False,
                failure_type="execution",
                label="column_not_found",
                error_code="column_not_found",
            )
        ],
    )
    miss = EvalItem(
        id="edge_2",
        question="问题",
        gold_sql="SELECT 1",
        category="edge",
        operators=("join", "count"),
        expected_error="syntax_error",
        error_code="column_not_found",
        failure_type="execution",
        attempts=[
            _attempt_record(
                1,
                ex=False,
                failure_type="execution",
                label="column_not_found",
                error_code="column_not_found",
            )
        ],
    )
    semantic = EvalItem(
        id="clear_1",
        question="问题",
        gold_sql="SELECT 1",
        category="clear",
        operators=("sum",),
        attempts=[
            _attempt_record(1, ex=False, failure_type="semantic", label="wrong_filter")
        ],
    )

    summary = summarize([hit, miss, semantic])

    assert summary["expected_error"] == {
        "total": 2,
        "matched": 1,
        "missed": 1,
        "by_code": {
            "column_not_found": {"total": 1, "matched": 1},
            "syntax_error": {"total": 1, "matched": 0},
        },
    }
    assert summary["attribution_by_category"] == {
        "clear": {"wrong_filter": 1},
        "edge": {"column_not_found": 2},
    }
    assert summary["attribution_by_operator"] == {
        "count": {"column_not_found": 2},
        "join": {"column_not_found": 1},
        "sum": {"wrong_filter": 1},
    }


def test_summarize_keeps_first_attempt_after_final_state_changes():
    recovered = EvalItem(
        id="recovered",
        question="问题",
        gold_sql="SELECT 1",
        execution_ok=True,
        ex=True,
        attempts=[
            _attempt_record(1, ex=False, failure_type="semantic", label="wrong_table"),
            _attempt_record(2, ex=True),
        ],
    )
    still_failing = EvalItem(
        id="still_failing",
        question="问题",
        gold_sql="SELECT 1",
        execution_ok=False,
        ex=False,
        error_code="column_not_found",
        failure_type="execution",
        attribution=Attribution(label="column_not_found", failure_type="execution"),
        attempts=[
            _attempt_record(1, ex=False, failure_type="semantic", label="wrong_filter"),
            _attempt_record(
                2,
                ex=False,
                failure_type="execution",
                label="column_not_found",
                error_code="column_not_found",
            ),
        ],
    )

    summary = summarize([recovered, still_failing])

    assert summary["ex"] == 1
    assert summary["ex_rate"] == 0.5
    assert summary["failure_types"] == {"semantic": 2}
    assert summary["semantic_failures"] == 2
    assert summary["semantic_errors"] == {"wrong_table": 1, "wrong_filter": 1}
    assert summary["attribution"] == {"wrong_table": 1, "wrong_filter": 1}
    assert summary["final_failure_types"] == {"execution": 1}


def test_summarize_groups_by_scope():
    global_item = EvalItem(
        id="global_1",
        question="问题",
        gold_sql="SELECT 1",
        execution_ok=True,
        ex=True,
    )
    customer_item = EvalItem(
        id="customer_1",
        question="问题",
        gold_sql="SELECT 1",
        scope="customer",
        execution_ok=True,
        ex=False,
    )

    summary = summarize([global_item, customer_item])

    assert summary["by_scope"] == {
        "customer": {
            "total": 1,
            "execution_ok": 1,
            "execution_rate": 1.0,
            "ex": 0,
            "ex_rate": 0.0,
            "noise_band_pp": 300.0,
        },
        "global": {
            "total": 1,
            "execution_ok": 1,
            "execution_rate": 1.0,
            "ex": 1,
            "ex_rate": 1.0,
            "noise_band_pp": 300.0,
        },
    }


def test_summarize_counts_ambiguous_intent():
    item = EvalItem(
        id="ambiguous_001",
        question="问题",
        gold_sql="SELECT 1",
        category="ambiguous",
        attempts=[
            _attempt_record(
                1, ex=False, failure_type="semantic", label="ambiguous_intent"
            )
        ],
    )

    summary = summarize([item])

    assert summary["ambiguous_intent_hits"] == 1
    assert summary["semantic_errors"] == {"ambiguous_intent": 1}


def test_summarize_reports_ex_rate_excluding_llm_errors():
    ok = EvalItem(
        id="ok", question="问题", gold_sql="SELECT 1", execution_ok=True, ex=True
    )
    failed = EvalItem(
        id="fail", question="问题", gold_sql="SELECT 1", execution_ok=True
    )
    llm = EvalItem(
        id="llm",
        question="问题",
        gold_sql="SELECT 1",
        error_code="llm_error: TimeoutError",
    )

    summary = summarize([ok, failed, llm])

    assert summary["llm_errors"] == 1
    assert summary["ex_rate"] == 0.3333
    assert summary["ex_rate_excluding_llm_errors"] == 0.5


def test_item_from_record_roundtrip():
    sample = EvalSample(
        id="clear_001",
        question="问题",
        gold_sql="SELECT 1",
        category="clear",
        difficulty="simple",
        split="dev",
        scope="customer",
    )
    item = EvalItem(
        id="clear_001",
        question="问题",
        gold_sql="SELECT 1",
        category="clear",
        difficulty="simple",
        split="dev",
        scope="customer",
        execution_ok=True,
        ex=False,
        attribution=Attribution(label="wrong_filter", failure_type="semantic"),
        attempts=[
            _attempt_record(1, ex=False, failure_type="semantic", label="wrong_filter")
        ],
    )

    record = records._to_record(1, sample, item)
    restored = records.item_from_record(record)

    assert restored.scope == "customer"
    assert restored.category == "clear"
    assert restored.split == "dev"
    assert restored.execution_ok is True
    assert restored.ex is False
    assert restored.attribution is not None
    assert restored.attribution.label == "wrong_filter"
    assert summarize([restored])["semantic_errors"] == {"wrong_filter": 1}


@pytest.mark.parametrize("legacy_meta", [False, True])
def test_evaluate_file_resume_skips_completed_samples(monkeypatch, tmp_path, legacy_meta):
    calls: list[str] = []

    def fake_generate(question, model, customer_unique_id=None, business_semantics=False):
        calls.append(question)
        return Generation(sql="SELECT 1", raw="SELECT 1", latency_s=0.01)

    _patch_pipeline(monkeypatch)
    monkeypatch.setattr(runner, "RunRecorder", RealRunRecorder)
    monkeypatch.setattr(single_case, "generate_sql", fake_generate)
    path = _write_dataset(tmp_path, splits=("dev", "dev"))
    run_dir = tmp_path / "run"

    first = runner.evaluate_file(
        path, limit=1, split="dev", stage="m0", save=True, run_dir=run_dir
    )
    meta_path = run_dir / "run.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["memory"] == {"enabled": False, "contract_version": 1, "snapshot_version": None}
    if legacy_meta:
        meta.pop("memory")
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
    second = runner.evaluate_file(
        path, split="dev", stage="m0", save=True, run_dir=run_dir, resume=True
    )

    assert len(first) == 1
    assert len(second) == 1
    assert len(calls) == 2

    items = (run_dir / "items.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["index"] for line in items] == [1, 2]

    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["total"] == 2
    assert summary["ex"] == 2


def test_evaluate_file_persists_pair_id_and_rejects_mismatched_resume(monkeypatch, tmp_path):
    _patch_pipeline(monkeypatch)
    monkeypatch.setattr(runner, "RunRecorder", RealRunRecorder)
    path = _write_dataset(tmp_path, splits=("dev",))
    run_dir = tmp_path / "run"

    runner.evaluate_file(path, split="dev", save=True, run_dir=run_dir, planning_pair_id="pair-a")

    meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert meta["planning_pair_id"] == "pair-a"

    with pytest.raises(ValueError, match="配对"):
        runner.evaluate_file(
            path, split="dev", save=True, run_dir=run_dir, resume=True, planning_pair_id="pair-b"
        )


def test_evaluate_file_selects_only_requested_dev_ids_in_order(monkeypatch, tmp_path):
    _patch_pipeline(monkeypatch)
    path = _write_dataset(tmp_path, splits=("dev", "test", "dev", "dev"))
    dev_first, test_sample, _, dev_last = [row["id"] for row in json.loads(path.read_text())]

    result = runner.evaluate_file(path, split="dev", sample_ids=[dev_last, dev_first], save=False)
    assert [item.id for item in result] == [dev_last, dev_first]

    with pytest.raises(ValueError, match="超出当前数据切分"):
        runner.evaluate_file(path, split="dev", sample_ids=[test_sample], save=False)


def test_evaluate_file_accepts_all_dev_sample_ids(monkeypatch, tmp_path):
    """sample_ids 覆盖整个 dev 切分时属于合法子集（`<=` 而非 `<`）。"""
    _patch_pipeline(monkeypatch)
    path = _write_dataset(tmp_path, splits=("dev", "dev", "test"))
    dev_ids = [row["id"] for row in json.loads(path.read_text()) if row["split"] == "dev"]

    result = runner.evaluate_file(path, split="dev", sample_ids=dev_ids, save=False)

    assert [item.id for item in result] == dev_ids


def test_evaluate_file_resume_rejects_changed_dataset(monkeypatch, tmp_path):
    _patch_pipeline(monkeypatch)
    monkeypatch.setattr(runner, "RunRecorder", RealRunRecorder)
    path = _write_dataset(tmp_path, splits=("dev",))
    run_dir = tmp_path / "run"
    runner.evaluate_file(path, split="dev", stage="m0", save=True, run_dir=run_dir)

    path.write_text(
        json.dumps(
            [
                {
                    "id": "clear_002",
                    "question": "订单数",
                    "gold_sql": "SELECT 1",
                    "category": "clear",
                    "difficulty": "simple",
                    "tables": [],
                    "operators": [],
                    "split": "dev",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="不一致"):
        runner.evaluate_file(
            path, split="dev", stage="m0", save=True, run_dir=run_dir, resume=True
        )


def test_evaluate_file_resume_requires_run_dir(monkeypatch, tmp_path):
    _patch_pipeline(monkeypatch)
    path = _write_dataset(tmp_path, splits=("dev",))

    with pytest.raises(ValueError, match="run-dir"):
        runner.evaluate_file(path, split="dev", stage="m0", save=True, resume=True)


def test_to_record_includes_ambiguity_slot():
    sample = EvalSample(
        id="ambiguous_001",
        question="问题",
        gold_sql="SELECT 1",
        category="ambiguous",
        ambiguity=Ambiguity(
            slot="sales_amount",
            user_intent="销售额含不含运费",
            candidate_sqls=("SELECT 1", "SELECT 2"),
        ),
    )

    record = records._to_record(
        1, sample, EvalItem(id="ambiguous_001", question="问题", gold_sql="SELECT 1")
    )

    assert record["sample"]["ambiguity_slot"] == "sales_amount"


def test_item_from_record_roundtrips_ambiguity_slot():
    sample = EvalSample(
        id="ambiguous_001",
        question="问题",
        gold_sql="SELECT 1",
        category="ambiguous",
        ambiguity=Ambiguity(
            slot="price_basis",
            user_intent="x",
            candidate_sqls=("SELECT 1", "SELECT 2"),
        ),
    )
    item = EvalItem(id="ambiguous_001", question="问题", gold_sql="SELECT 1")

    record = records._to_record(1, sample, item)
    restored = records.item_from_record(record)

    assert restored.ambiguity_slot == "price_basis"


def test_summarize_groups_by_ambiguity_with_na_bucket():
    items = [
        EvalItem(
            id="a", question="", gold_sql="", ambiguity_slot="sales_amount", ex=True
        ),
        EvalItem(
            id="b", question="", gold_sql="", ambiguity_slot="sales_amount", ex=False
        ),
        EvalItem(
            id="c", question="", gold_sql="", ambiguity_slot="price_basis", ex=True
        ),
        EvalItem(id="d", question="", gold_sql="", ex=True),  # 无歧义 → n/a
    ]

    summary = summarize(items)
    by_amb = summary["by_ambiguity"]

    assert by_amb["sales_amount"]["total"] == 2
    assert by_amb["sales_amount"]["ex"] == 1
    assert by_amb["price_basis"]["total"] == 1
    assert by_amb["n/a"]["total"] == 1
    # 每个切片块都带噪声带（n=2 → 150.0pp）
    assert by_amb["sales_amount"]["noise_band_pp"] == 150.0


def test_summarize_groups_by_table_count_and_operator():
    items = [
        EvalItem(
            id="a", question="", gold_sql="", tables=("orders",), operators=("count",), ex=True
        ),
        EvalItem(
            id="b",
            question="",
            gold_sql="",
            tables=("orders", "customers"),
            operators=("join",),
            ex=False,
        ),
        EvalItem(
            id="c",
            question="",
            gold_sql="",
            tables=("orders", "customers", "payments"),
            operators=("sum", "join"),
            ex=True,
        ),
        EvalItem(id="d", question="", gold_sql="", ex=True),  # 无 tables/operators
    ]

    summary = summarize(items)

    by_tc = summary["by_table_count"]
    assert by_tc["1"]["total"] == 1
    assert by_tc["2"]["total"] == 1
    assert by_tc["3"]["total"] == 1
    assert by_tc["0"]["total"] == 1  # tables=() → 0 表

    by_op = summary["by_operator"]
    assert by_op["count"]["total"] == 1
    assert by_op["join"]["total"] == 2  # b、c 都属 join（一条样本可落多个桶）
    assert by_op["sum"]["total"] == 1
    assert by_op["untagged"]["total"] == 1  # d 无 operators → 回退 untagged


def test_evaluate_file_applies_fast_slice(monkeypatch, tmp_path):
    _patch_pipeline(monkeypatch)
    path = _write_dataset(tmp_path, splits=tuple("dev" for _ in range(6)))

    results = runner.evaluate_file(path, split="dev", save=True, fast=3)

    assert len(results) == 3
    kwargs = FakeRecorder.created_kwargs
    assert kwargs["fast_size"] == 3
    assert kwargs["fast_seed"] == 42
    assert len(FakeRecorder.last.records) == 3


def test_evaluate_file_default_fast_is_none(monkeypatch, tmp_path):
    _patch_pipeline(monkeypatch)
    path = _write_dataset(tmp_path, splits=("dev", "dev"))

    runner.evaluate_file(path, split="dev", save=True)

    assert FakeRecorder.created_kwargs["fast_size"] is None


# ---------------------------------------------------------------------------
# 行为保护测试（4.3.3 重构前的安全网）
#   1. 旧单轮记录（无 clarify 块）仍可加载并正常汇总
#   2. 续跑合并后的汇总 == 一次性汇总（item_from_record 不得改变任何汇总字段）
#   3. 多轮回退往返后，终态字段全部来自 final_turn 对应的轮（而非最后一轮）
# 任一失败都说明旧行为被破坏。
# ---------------------------------------------------------------------------

def _protect_attempt(
    number: int,
    *,
    sql: str,
    execution_ok: bool,
    ex: bool,
    error_code: str | None = None,
    failure_type: str | None = None,
    label: str | None = None,
    latency_s: float = 0.1,
) -> dict:
    attribution = None
    if failure_type and label:
        attribution = {
            "label": label,
            "failure_type": failure_type,
            "source": "rule",
            "detail": "",
            "evidence": {},
        }
    return {
        "attempt": number,
        "sql": sql,
        "raw_output": sql,
        "raw_truncated": False,
        "execution_ok": execution_ok,
        "error_code": error_code,
        "error_message": None,
        "result_hash": f"h{number}",
        "row_count": 1,
        "truncated": False,
        "ex": ex,
        "latency_s": latency_s,
        "tokens": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        "attribution": attribution,
    }


def _protect_sample(item: "EvalItem") -> EvalSample:
    ambiguity = None
    if item.ambiguity_slot:
        ambiguity = Ambiguity(
            slot=item.ambiguity_slot,
            user_intent="x",
            candidate_sqls=("SELECT 1", "SELECT 2"),
        )
    return EvalSample(
        id=item.id,
        question=item.question,
        gold_sql=item.gold_sql,
        category=item.category,
        split=item.split,
        ambiguity=ambiguity,
    )


def test_item_from_record_loads_old_format_without_clarify_block():
    """M0/M1 时代记录没有 clarify 键，必须仍能加载并正常汇总。"""
    attempt = _protect_attempt(1, sql="SELECT 1", execution_ok=True, ex=True)
    old_record = {
        "schema_version": 1,
        "index": 1,
        "sample": {
            "id": "clear_001",
            "question": "订单数",
            "category": "clear",
            "difficulty": "simple",
            "split": "dev",
            "scope": "global",
            "tables": [],
            "operators": [],
            "ambiguity_slot": None,
        },
        "gold": {"sql": "SELECT 1", "result_hash": "h", "row_count": 1, "truncated": False},
        "attempts": [attempt],
        "first_attempt": attempt,
        "final": {
            "sql": "SELECT 1",
            "ex": True,
            "attempt_count": 1,
            "error_code": None,
            "failure_type": None,
            "expected_error_hit": None,
        },
        "attribution": None,
        # 刻意不含 "clarify" 键，模拟升级前的落盘格式
    }
    assert "clarify" not in old_record

    restored = records.item_from_record(old_record)

    assert restored.final_turn == 1
    assert restored.execution_ok is True
    assert restored.ex is True
    assert restored.attempts == [attempt]

    summary = summarize([restored])
    assert summary["total"] == 1
    assert summary["ex"] == 1
    assert summary["execution_ok"] == 1
    # 无 clarify 块的旧记录：EX@first == EX@final，澄清统计关闭
    assert summary["ex_first"] == summary["ex_final"] == 1
    assert summary["clarify"] == {"enabled": False}


def test_summarize_reports_ex_first_final_and_clarify_stats():
    """4.3.4：EX@first / EX@final、双向转移、轮数、outcome、终止原因与成本拆分。"""
    detection = {
        "divergent": True,
        "tokens": {"input_tokens": 3, "output_tokens": 1, "total_tokens": 4},
        "latency_s": 0.5,
    }
    fixed = EvalItem(
        id="ambiguous_001",
        question="q",
        gold_sql="g",
        category="ambiguous",
        split="dev",
        ambiguity_slot="sales_amount",
        execution_ok=True,
        ex=True,
        latency_s=0.4,
        final_turn=2,
        max_turns=2,
        asked_slot="sales_amount",
        clarify_detection=detection,
        oracle_outcome=OUTCOME_MATCHED,
        terminated_reason=TERM_CLARIFIED,
        attempts=[
            _protect_attempt(1, sql="SELECT 1", execution_ok=True, ex=False),
            _protect_attempt(2, sql="SELECT 2", execution_ok=True, ex=True),
        ],
    )
    regressed = EvalItem(
        id="ambiguous_002",
        question="q",
        gold_sql="g",
        category="ambiguous",
        split="dev",
        ambiguity_slot="sales_amount",
        execution_ok=True,
        ex=False,
        failure_type="semantic",
        latency_s=0.4,
        final_turn=2,
        max_turns=2,
        asked_slot="sales_amount",
        clarify_detection=None,
        oracle_outcome=OUTCOME_WRONG_SLOT,
        terminated_reason=TERM_CLARIFIED,
        attempts=[
            _protect_attempt(1, sql="SELECT 1", execution_ok=True, ex=True),
            # 缺 latency / tokens 的轮次走默认分支，不得把成本算成非零
            {
                **_protect_attempt(2, sql="SELECT 2", execution_ok=True, ex=False),
                "latency_s": None,
                "tokens": None,
            },
        ],
    )
    untouched = EvalItem(
        id="clear_003",
        question="q",
        gold_sql="g",
        category="clear",
        split="dev",
        execution_ok=True,
        ex=True,
        final_turn=1,
        max_turns=2,
        clarify_detection={
            "divergent": False,
            "tokens": None,
            "latency_s": None,
        },
        terminated_reason=TERM_NO_CLARIFY,
        attempts=[_protect_attempt(1, sql="SELECT 1", execution_ok=True, ex=True)],
    )
    degraded = EvalItem(
        id="ambiguous_004",
        question="q",
        gold_sql="g",
        category="ambiguous",
        split="dev",
        ambiguity_slot="date_basis",
        execution_ok=True,
        ex=True,
        final_turn=1,
        max_turns=2,
        clarify_detection=None,
        oracle_outcome=OUTCOME_UNMAPPED,
        terminated_reason=TERM_DEGRADED,
        attempts=[_protect_attempt(1, sql="SELECT 1", execution_ok=True, ex=True)],
    )

    summary = summarize([fixed, regressed, untouched, degraded])

    # 首轮基线 EX 与终态 EX 分开：fixed / regressed 各不影响净增
    assert summary["ex_first"] == 3
    assert summary["ex_final"] == summary["ex"] == 3
    assert summary["ex_first_rate"] == summary["ex_final_rate"] == 0.75
    assert summary["transitions"] == {
        "both_pass": 2,
        "fixed": 1,
        "regressed": 1,
        "both_fail": 0,
        "net": 0,
        "fixed_ids": ["ambiguous_001"],
        "regressed_ids": ["ambiguous_002"],
    }

    clarify = summary["clarify"]
    assert clarify["enabled"] is True
    assert clarify["items"] == 4
    assert clarify["detected"] == 2
    assert clarify["divergent"] == 1
    assert clarify["asked"] == 2
    assert clarify["avg_turns_all"] == 1.5
    assert clarify["avg_turns_asked"] == 2.0
    assert clarify["oracle_outcomes"] == {
        "matched": 1,
        "unmapped_intent": 1,
        "wrong_slot": 1,
    }
    assert clarify["terminated_reasons"] == {
        "clarified": 2,
        "degraded": 1,
        "no_clarify": 1,
    }
    assert clarify["degraded"] == 1
    # 成本拆分：检测 + 首轮 + 澄清轮 = 总计
    assert clarify["tokens"]["detection"] == {
        "input_tokens": 3,
        "output_tokens": 1,
        "total_tokens": 4,
    }
    assert clarify["tokens"]["first_turn"] == {
        "input_tokens": 4,
        "output_tokens": 4,
        "total_tokens": 8,
    }
    assert clarify["tokens"]["clarify_turns"] == {
        "input_tokens": 1,
        "output_tokens": 1,
        "total_tokens": 2,
    }
    assert clarify["tokens"]["total"] == {
        "input_tokens": 8,
        "output_tokens": 6,
        "total_tokens": 14,
    }
    assert clarify["latency_s"] == {
        "detection": 0.5,
        "first_turn": 0.4,
        "clarify_turns": 0.1,
        "total": 1.0,
    }


def test_summarize_empty_returns_total_zero():
    assert summarize([]) == {"total": 0}


def test_clarify_stats_defaults_without_asks_or_metrics():
    """无追问 / 无降级 / 缺 latency 与 tokens 时走默认分支。"""
    no_metrics = {
        **_protect_attempt(1, sql="SELECT 1", execution_ok=True, ex=True),
        "latency_s": None,
        "tokens": None,
    }
    common = {
        "question": "q",
        "gold_sql": "g",
        "category": "clear",
        "split": "dev",
        "execution_ok": True,
        "ex": True,
        "max_turns": 2,
        "terminated_reason": TERM_NO_CLARIFY,
    }
    items = [
        EvalItem(id="a", asked_slot="sales_amount", attempts=[no_metrics], **common),
        EvalItem(id="b", asked_slot=None, attempts=[no_metrics], **common),
        EvalItem(id="c", asked_slot=None, attempts=[no_metrics], **common),
    ]

    stats = summarize(items)["clarify"]

    assert stats["asked"] == 1
    assert stats["avg_turns_asked"] == 0.0
    assert stats["degraded"] == 0
    assert stats["latency_s"]["first_turn"] == 0.0
    assert stats["tokens"]["first_turn"]["total_tokens"] == 0


@pytest.mark.parametrize("memory", [None, {"status": "skipped", "reason": "disabled", "hit": None}])
def test_resume_roundtrip_preserves_clarify_stats_and_fields(memory):
    """续跑还原完整 clarify 字段后，汇总与一次性运行完全一致。"""
    item = EvalItem(
        id="ambiguous_001",
        question="q",
        gold_sql="g",
        category="ambiguous",
        split="dev",
        ambiguity_slot="sales_amount",
        execution_ok=True,
        ex=True,
        latency_s=0.2,
        tokens={"input_tokens": 2, "output_tokens": 2, "total_tokens": 4},
        final_turn=2,
        max_turns=2,
        asked_slot="sales_amount",
        clarify_detection={
            "divergent": True,
            "tokens": {"input_tokens": 3, "output_tokens": 1, "total_tokens": 4},
            "latency_s": 0.5,
        },
        oracle_outcome=OUTCOME_MATCHED,
        terminated_reason=TERM_CLARIFIED,
        attempts=[
            _protect_attempt(1, sql="SELECT 1", execution_ok=True, ex=False),
            _protect_attempt(2, sql="SELECT 2", execution_ok=True, ex=True),
        ],
    )
    record = records._to_record(1, _protect_sample(item), item)
    if memory is not None:
        record["memory"] = memory
    restored = records.item_from_record(record)

    assert restored.clarify_detection == item.clarify_detection
    assert restored.oracle_outcome == OUTCOME_MATCHED
    assert restored.asked_slot == "sales_amount"
    assert restored.terminated_reason == TERM_CLARIFIED
    assert restored.max_turns == 2

    fresh_summary = summarize([item])
    resumed_summary = summarize([restored])
    assert resumed_summary == fresh_summary
    assert resumed_summary["clarify"]["enabled"] is True
    assert resumed_summary["transitions"]["fixed"] == 1


def test_resume_roundtrip_summary_matches_fresh_summary():
    """续跑后汇总 == 一次性汇总：item_from_record 不得改变任何汇总字段。

    续跑路径会把历史记录经 item_from_record 还原后再 summarize；这里直接验证
    往返前后 summarize 输出完全一致（含执行率、失败分布、归因、按类别/难度分组、
    token 与耗时）。
    """
    items = [
        EvalItem(
            id="clear_001",
            question="q1",
            gold_sql="SELECT count(*) FROM orders",
            category="clear",
            split="dev",
            execution_ok=True,
            ex=True,
            latency_s=0.1,
            tokens={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
            attempts=[
                _protect_attempt(1, sql="SELECT 1", execution_ok=True, ex=True, latency_s=0.1)
            ],
        ),
        EvalItem(
            id="clear_002",
            question="q2",
            gold_sql="SELECT count(*) FROM orders",
            category="clear",
            split="dev",
            execution_ok=False,
            ex=False,
            error_code="syntax_error",
            failure_type="execution",
            latency_s=0.2,
            tokens={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
            attribution=Attribution(
                label="syntax_error", failure_type="execution", source="sandbox"
            ),
            attempts=[
                _protect_attempt(
                    1,
                    sql="SELECT bad",
                    execution_ok=False,
                    ex=False,
                    error_code="syntax_error",
                    failure_type="execution",
                    label="syntax_error",
                    latency_s=0.2,
                )
            ],
        ),
        EvalItem(
            id="ambiguous_003",
            question="q3",
            gold_sql="SELECT count(*) FROM orders",
            category="ambiguous",
            split="dev",
            ambiguity_slot="sales_amount",
            execution_ok=True,
            ex=False,
            failure_type="semantic",
            latency_s=0.3,
            tokens={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
            attribution=Attribution(label="wrong_filter", failure_type="semantic"),
            attempts=[
                _protect_attempt(
                    1,
                    sql="SELECT 2",
                    execution_ok=True,
                    ex=False,
                    failure_type="semantic",
                    label="wrong_filter",
                    latency_s=0.3,
                )
            ],
        ),
    ]

    fresh_summary = summarize(items)
    resumed_summary = summarize(
        [
            records.item_from_record(records._to_record(i, _protect_sample(it), it))
            for i, it in enumerate(items, start=1)
        ]
    )

    assert resumed_summary == fresh_summary


def test_item_from_record_picks_final_turn_not_last_attempt():
    """多轮回退（final_turn=1）往返后，终态字段必须来自第 1 轮，而非失败的最后一轮。

    回归点：旧实现用 attempts[-1] 还原 execution_ok / latency_s / result_truncated，
    导致回退场景 execution_ok 被误判为 False。
    """
    item = EvalItem(
        id="ambiguous_099",
        question="q",
        gold_sql="SELECT count(*) FROM orders",
        category="ambiguous",
        split="dev",
        predicted_sql="SELECT good",  # 顶层终态取自回退的第 1 轮
        execution_ok=True,
        ex=False,
        error_code=None,
        failure_type="semantic",
        final_turn=1,
        latency_s=0.8,
        tokens={"input_tokens": 2, "output_tokens": 2, "total_tokens": 4},
        attempts=[
            _protect_attempt(
                1,
                sql="SELECT good",
                execution_ok=True,
                ex=False,
                failure_type="semantic",
                label="wrong_filter",
                latency_s=0.5,
            ),
            _protect_attempt(
                2,
                sql="SELECT bad",
                execution_ok=False,
                ex=False,
                error_code="syntax_error",
                failure_type="execution",
                label="syntax_error",
                latency_s=0.3,
            ),
        ],
    )

    record = records._to_record(1, _protect_sample(item), item)
    assert record["clarify"]["final_turn"] == 1

    restored = records.item_from_record(record)

    # 终态字段全部来自第 1 轮（回退轮），不能被第 2 轮的失败污染
    assert restored.final_turn == 1
    assert restored.predicted_sql == "SELECT good"
    assert restored.ex is False
    assert restored.error_code is None
    assert restored.failure_type == "semantic"
    assert restored.execution_ok is True  # 关键：旧实现会取到第 2 轮的 False
    assert restored.latency_s == 0.5  # 取采用轮的耗时，而非最后一轮

    # 汇总层也不能把回退项误判为未执行
    summary = summarize([restored])
    assert summary["execution_ok"] == 1
    assert summary["ex"] == 0
    assert summary["total"] == 1


def test_item_from_record_supports_final_turn_greater_than_one():
    """正向：final_turn=2 时取第 2 轮（澄清成功采用澄清轮），往返一致。"""
    item = EvalItem(
        id="ambiguous_098",
        question="q",
        gold_sql="SELECT count(*) FROM orders",
        category="ambiguous",
        split="dev",
        predicted_sql="SELECT clarified",
        execution_ok=True,
        ex=True,
        final_turn=2,
        latency_s=0.9,
        tokens={"input_tokens": 2, "output_tokens": 2, "total_tokens": 4},
        attempts=[
            _protect_attempt(
                1,
                sql="SELECT first",
                execution_ok=True,
                ex=False,
                failure_type="semantic",
                label="wrong_filter",
                latency_s=0.4,
            ),
            _protect_attempt(
                2,
                sql="SELECT clarified",
                execution_ok=True,
                ex=True,
                latency_s=0.5,
            ),
        ],
    )

    restored = records.item_from_record(records._to_record(1, _protect_sample(item), item))

    assert restored.final_turn == 2
    assert restored.predicted_sql == "SELECT clarified"
    assert restored.ex is True
    assert restored.execution_ok is True
    assert restored.latency_s == 0.5


def test_item_from_record_clamps_invalid_final_turn():
    """final_turn 越界时夹取到合法范围，不抛异常（防御脏数据）。"""
    attempt = _protect_attempt(1, sql="SELECT 1", execution_ok=True, ex=True)
    record = {
        "sample": {"id": "x", "question": "q", "category": "clear"},
        "gold": {"sql": "SELECT 1"},
        "attempts": [attempt],
        "final": {"sql": "SELECT 1", "ex": True},
        "clarify": {"final_turn": 5},  # 只有 1 轮，应夹取为 1
    }
    restored = records.item_from_record(record)
    assert restored.final_turn == 1
    assert restored.execution_ok is True


# ---------------------------------------------------------------------------
# 4.3.3 evaluate_file 澄清分支：分发到 evaluate_one_clarified 并落盘 clarify 块
# ---------------------------------------------------------------------------

def _fake_clarified_factory(captured: dict):
    """替换 clarify_eval.evaluate_one_clarified，返回可控的 (item, result, sim)。"""

    def fake(
        sample,
        gold_cache,
        *,
        sql_model,
        fast_model,
        business_semantics,
        max_turns,
        repair=False,
        max_repairs=None,
    ):
        captured["sample_ids"] = captured.get("sample_ids", []) + [sample.id]
        captured["business_semantics"] = business_semantics
        captured["max_turns"] = max_turns
        captured["sql_model"] = sql_model
        captured["fast_model"] = fast_model
        captured["repair"] = repair
        captured["max_repairs"] = max_repairs

        item = EvalItem(
            id=sample.id,
            question=sample.question,
            gold_sql=sample.gold_sql,
            category=sample.category,
            split=sample.split,
            predicted_sql="SELECT 2",
            execution_ok=True,
            ex=True,
            final_turn=2,
            latency_s=0.2,
            attempts=[
                _protect_attempt(1, sql="SELECT 1", execution_ok=True, ex=False,
                                 failure_type="semantic", label="wrong_filter"),
                _protect_attempt(2, sql="SELECT 2", execution_ok=True, ex=True),
            ],
        )
        tokens = {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}
        turns = (
            ClarifyTurn(turn=1, asked_slot=None, options=(), answer=None,
                        sql="SELECT 1", execution_ok=True, ex=False, error_code=None,
                        latency_s=0.1, tokens=tokens),
            ClarifyTurn(turn=2, asked_slot="sales_amount", options=(),
                        answer="sales_amount__gte", sql="SELECT 2", execution_ok=True,
                        ex=True, error_code=None, latency_s=0.1, tokens=tokens),
        )
        result = ClarifyResult(
            question=sample.question,
            turns=turns,
            final_turn=2,
            detection=None,
            business_semantics=business_semantics,
            max_turns=max_turns,
            terminated_reason=TERM_CLARIFIED,
        )
        sim = UserSimulator(sample)
        sim._last_answer = SimulatorAnswer(
            option_id="sales_amount__gte", outcome=OUTCOME_MATCHED
        )
        return item, result, sim

    return fake


def test_evaluate_file_clarify_dispatches_and_records_clarify_block(
    monkeypatch, tmp_path
):
    _patch_pipeline(monkeypatch)
    path = _write_dataset(tmp_path, splits=("dev", "dev"))

    captured: dict = {}
    monkeypatch.setattr(
        "sqlmate.evaluation.clarify.clarify_eval.evaluate_one_clarified",
        _fake_clarified_factory(captured),
    )

    results = runner.evaluate_file(
        path, split="dev", save=True, clarify=True,
        max_turns=2, business_semantics=True,
    )

    # 分发正确：两题都走了澄清分支，fast 模型被单独创建
    assert len(results) == 2
    assert captured["sample_ids"] == ["clear_001", "clear_002"]
    assert captured["max_turns"] == 2
    assert captured["business_semantics"] is True
    assert captured["fast_model"] is not captured["sql_model"]

    # RunRecorder 收到澄清开关与轮次
    assert FakeRecorder.created_kwargs["clarify"] is True
    assert FakeRecorder.created_kwargs["max_turns"] == 2

    # items.jsonl 记录的 clarify 块含 final_turn + 轨迹字段（由真实 clarify_block_meta 生成）
    record = FakeRecorder.last.records[0]
    clarify = record["clarify"]
    assert clarify["final_turn"] == 2
    assert clarify["oracle_outcome"] == OUTCOME_MATCHED
    assert clarify["asked_slot"] == "sales_amount"
    assert clarify["terminated_reason"] == TERM_CLARIFIED
    assert clarify["max_turns"] == 2
    assert clarify["detection"] is None
    # 顶层终态来自 final_turn=2（attempts[1]）
    assert record["final"]["sql"] == "SELECT 2"
    assert record["final"]["ex"] is True


def test_evaluate_file_without_clarify_keeps_single_round_path(monkeypatch, tmp_path):
    """默认 clarify=False 时不调用澄清分支，保持 M0/M1 单轮行为。"""
    _patch_pipeline(monkeypatch)
    path = _write_dataset(tmp_path, splits=("dev",))

    called = {"clarified": 0}

    def spy(*args, **kwargs):
        called["clarified"] += 1
        raise AssertionError("不应调用 evaluate_one_clarified")

    monkeypatch.setattr(
        "sqlmate.evaluation.clarify.clarify_eval.evaluate_one_clarified", spy
    )

    results = runner.evaluate_file(path, split="dev", save=True)

    assert len(results) == 1
    assert called["clarified"] == 0
    # 单轮记录的 clarify 块只有 final_turn=1，无轨迹字段
    clarify = FakeRecorder.last.records[0]["clarify"]
    assert clarify == {"final_turn": 1}
    assert FakeRecorder.created_kwargs["clarify"] is False


def test_transition_summary_covers_all_four_outcomes():
    items = [
        EvalItem(
            id=name, question="q", gold_sql="SELECT 1", ex=final,
            execution_ok=True,
            attempts=[{"ex": first}, {"ex": final}], final_turn=2,
        )
        for name, first, final in [
            ("stable_pass", True, True), ("repair", False, True),
            ("regress", True, False), ("stable_fail", False, False),
        ]
    ]
    summary = summarize(items)
    assert summary["transitions"] == {
        "both_pass": 1, "fixed": 1, "regressed": 1, "both_fail": 1,
        "net": 0, "fixed_ids": ["repair"], "regressed_ids": ["regress"],
    }
    assert summary["ex_first"] == summary["ex_final"] == 2
    assert summary["ex_first_rate"] == summary["ex_final_rate"] == 0.5


def test_summary_rates_keep_full_denominator_and_latency_precision():
    items = [
        EvalItem(
            id=str(index), question="q", gold_sql="SELECT 1",
            ex=index == 0, execution_ok=index < 2,
            error_code="llm_error: RuntimeError" if index == 2 else None,
            latency_s=latency,
        )
        for index, latency in enumerate([0.12345, 0.23456, 0.34567])
    ]
    summary = summarize(items)
    assert summary["execution_rate"] == 0.6667
    assert summary["ex_rate"] == summary["ex_first_rate"] == summary["ex_final_rate"] == 0.3333
    assert summary["ex_rate_excluding_llm_errors"] == 0.5
    assert summary["avg_latency_s"] == 0.235
    assert summary["p50_latency_s"] == 0.235
    assert summary["p95_latency_s"] == summary["max_latency_s"] == 0.346
    assert summary["unknown_semantic"] == 0


def test_legacy_record_without_attempts_keeps_safe_defaults():
    restored = records.item_from_record({
        "sample": {"id": "legacy", "question": "q"},
        "gold": {"sql": "SELECT 1"},
        "attempts": [], "clarify": {"final_turn": 2},
        "final": {"sql": "", "ex": False},
    })
    assert restored.final_turn == 1
    assert restored.latency_s == 0.0
    assert restored.gold_row_count == 0
    assert restored.result_row_count == 0
    assert restored.tokens is None
    assert restored.execution_ok is False


def test_llm_error_reference_rate_rounds_to_four_places():
    items = [
        EvalItem(id=str(i), question="q", gold_sql="SELECT 1", ex=i == 0,
                        error_code="llm_error: RuntimeError" if i == 3 else None)
        for i in range(4)
    ]
    summary = summarize(items)
    assert summary["ex_rate"] == 0.25
    assert summary["ex_rate_excluding_llm_errors"] == 0.3333


@pytest.mark.parametrize('length,truncated', [(4000, False), (4001, True)])
def test_failed_gold_metadata_and_raw_truncation_boundary(monkeypatch, length, truncated):
    sample = _sample()
    monkeypatch.setattr(single_case, 'generate_sql', lambda *args, **kwargs:
                        Generation(sql='SELECT 1', raw='x' * length, latency_s=0.1))
    monkeypatch.setattr(single_case, 'execute_sql', lambda sql:
                        SandboxResult(ok=True, columns=['n'], rows=[(1,)], row_count=1))
    item = single_case.evaluate_one(
        sample, {sample.gold_sql: SandboxResult(ok=False, error_code='syntax_error')}, model=object(),
    )
    assert item.gold_row_count == 0
    assert item.gold_truncated is False
    assert item.raw_truncated is truncated
    assert item.failure_type == 'gold'


def test_evaluate_file_aborts_after_recording_item_over_token_budget(monkeypatch, tmp_path):
    # _patch_pipeline 每题生成 2 tokens；上限 2 时第二题记录后累计 4 才触发中止
    _patch_pipeline(monkeypatch)
    path = _write_dataset(tmp_path, splits=("dev", "dev", "dev"))

    with pytest.raises(runner.TokenBudgetExceeded) as excinfo:
        runner.evaluate_file(path, split="dev", save=True, max_total_tokens=2)

    assert excinfo.value.spent == 4
    assert excinfo.value.budget == 2
    assert FakeRecorder.last is not None
    assert len(FakeRecorder.last.records) == 2
    assert isinstance(FakeRecorder.last.failed, runner.TokenBudgetExceeded)


def test_evaluate_file_without_recorder_starts_token_budget_at_zero(monkeypatch, tmp_path):
    """未落盘续跑时初始已花费必须是 0，恰好用满上限不应中止。"""
    _patch_pipeline(monkeypatch)
    path = _write_dataset(tmp_path, splits=("dev",))

    results = runner.evaluate_file(path, split="dev", save=False, max_total_tokens=2)

    assert len(results) == 1


def test_records_total_tokens_sums_attempts_and_detection():
    records = [
        {"attempts": [{"tokens": {"total_tokens": 10}}], "clarify": {}},
        {
            "attempts": [
                {"tokens": {"total_tokens": 5}},
                {"tokens": {"total_tokens": 7}},
            ],
            "clarify": {"detection": {"tokens": {"total_tokens": 3}}},
        },
        {"attempts": [{"tokens": None}], "clarify": {}},
    ]
    assert runner._records_total_tokens(records) == 25
