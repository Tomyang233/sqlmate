import json
from pathlib import Path

import pytest

from sqlmate.agent.generate import Generation
from sqlmate.evaluation import runner
from sqlmate.evaluation.artifacts import RunRecorder as RealRunRecorder
from sqlmate.evaluation.attribution import UNKNOWN_LABEL, Attribution
from sqlmate.evaluation.dataset import EvalSample, SemanticNote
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
        runner,
        "generate_sql",
        lambda question, model, customer_unique_id=None, business_semantics=False: Generation(
            sql="SELECT 1",
            raw="SELECT 1",
            latency_s=0.01,
            tokens={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        ),
    )
    monkeypatch.setattr(
        runner,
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

    monkeypatch.setattr(runner, "generate_sql", fake_generate)
    path = _write_dataset(tmp_path, splits=("dev", "dev"))

    runner.evaluate_file(
        path, split="dev", stage="m1", save=True, business_semantics=True
    )

    assert FakeRecorder.created_kwargs["business_semantics"] is True
    assert flags == [True, True]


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


def test_evaluate_one_forwards_customer_identity(monkeypatch):
    identities: list[str | None] = []

    def fake_generate(question, model, customer_unique_id=None, business_semantics=False):
        identities.append(customer_unique_id)
        return Generation(sql="SELECT 1", raw="SELECT 1", latency_s=0.01)

    monkeypatch.setattr(runner, "generate_sql", fake_generate)
    monkeypatch.setattr(
        runner,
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
    runner.evaluate_one(customer_sample, {}, model=object())
    runner.evaluate_one(_sample(), {}, model=object())

    assert identities == ["abc123", None]


def test_evaluate_one_forwards_business_semantics(monkeypatch):
    flags: list[bool] = []

    def fake_generate(
        question, model, customer_unique_id=None, business_semantics=False
    ):
        flags.append(business_semantics)
        return Generation(sql="SELECT 1", raw="SELECT 1", latency_s=0.01)

    monkeypatch.setattr(runner, "generate_sql", fake_generate)
    monkeypatch.setattr(
        runner,
        "execute_sql",
        lambda sql: SandboxResult(ok=True, columns=["n"], rows=[(1,)], row_count=1),
    )

    runner.evaluate_one(_sample(), {}, model=object(), business_semantics=True)
    runner.evaluate_one(_sample(), {}, model=object())

    assert flags == [True, False]


def test_evaluate_one_attributes_semantic_failure(monkeypatch):
    monkeypatch.setattr(
        runner,
        "generate_sql",
        lambda question, model, customer_unique_id=None, business_semantics=False: Generation(
            sql="SELECT count(*) FROM customers", raw="SELECT count(*) FROM customers", latency_s=0.01
        ),
    )

    def fake_execute(sql: str) -> SandboxResult:
        rows = [(2,)] if "customers" in sql.lower() else [(1,)]
        return SandboxResult(ok=True, columns=["n"], rows=rows, row_count=1)

    monkeypatch.setattr(runner, "execute_sql", fake_execute)

    sample = _sample()
    result = runner.evaluate_one(sample, {}, model=object())

    assert result.failure_type == "semantic"
    assert result.attribution is not None
    assert result.attribution.label == "wrong_table"
    assert result.attempts[0]["attribution"]["label"] == "wrong_table"
    assert result.attempts[0]["attribution"]["failure_type"] == "semantic"

    record = runner._to_record(1, sample, result)
    assert result.attempts[0]["attempt"] == 1
    assert record["first_attempt"] == result.attempts[0]
    assert record["attribution"] == result.attempts[0]["attribution"]
    assert record["final"]["failure_type"] == "semantic"
    assert record["attribution"]["label"] == "wrong_table"
    assert record["attribution"]["source"] == "rule"


def test_evaluate_one_attributes_execution_error(monkeypatch):
    monkeypatch.setattr(
        runner,
        "generate_sql",
        lambda question, model, customer_unique_id=None, business_semantics=False: Generation(
            sql="SELECT nope FROM orders", raw="SELECT nope FROM orders", latency_s=0.01
        ),
    )
    monkeypatch.setattr(
        runner,
        "execute_sql",
        lambda sql: SandboxResult(
            ok=False, error_code="column_not_found", error_message='column "nope" does not exist'
        ),
    )

    result = runner.evaluate_one(_sample(), {}, model=object())

    assert result.failure_type == "execution"
    assert result.execution_ok is False
    assert result.attribution is not None
    assert result.attribution.label == "column_not_found"
    assert result.attribution.source == "sandbox"
    assert result.attribution.detail == 'column "nope" does not exist'
    assert result.attempts[0]["ex"] is False
    assert result.attempts[0]["attempt"] == 1
    assert result.attempts[0]["attribution"]["label"] == "column_not_found"


def test_evaluate_one_attributes_gold_error(monkeypatch):
    monkeypatch.setattr(
        runner,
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

    monkeypatch.setattr(runner, "execute_sql", fake_execute)

    result = runner.evaluate_one(
        _sample("SELECT count(*) FROM customers"), {}, model=object()
    )

    assert result.failure_type == "gold"
    assert result.attribution is not None
    assert result.attribution.label == "gold_error: syntax_error"
    assert result.attribution.detail == "bad gold"
    assert result.attempts[0]["attempt"] == 1


def test_evaluate_one_records_generation_error_attempt(monkeypatch):
    def fake_generate(
        question: str,
        model: object,
        customer_unique_id: str | None = None,
        business_semantics: bool = False,
    ) -> Generation:
        raise RuntimeError("gateway down")

    monkeypatch.setattr(runner, "generate_sql", fake_generate)

    sample = _sample()
    result = runner.evaluate_one(sample, {}, model=object())

    assert result.failure_type == "generation"
    assert len(result.attempts) == 1
    attempt = result.attempts[0]
    assert attempt["attempt"] == 1
    assert attempt["error_code"] == "llm_error: RuntimeError"
    assert attempt["execution_ok"] is False
    assert attempt["ex"] is False
    assert attempt["attribution"]["failure_type"] == "generation"

    record = runner._to_record(1, sample, result)
    assert record["final"]["attempt_count"] == 1
    assert record["first_attempt"] == attempt


def test_evaluate_one_exact_match_has_no_attribution(monkeypatch):
    monkeypatch.setattr(
        runner,
        "generate_sql",
        lambda question, model, customer_unique_id=None, business_semantics=False: Generation(
            sql="SELECT count(*) FROM orders", raw="SELECT count(*) FROM orders", latency_s=0.01
        ),
    )
    monkeypatch.setattr(
        runner,
        "execute_sql",
        lambda sql: SandboxResult(ok=True, columns=["n"], rows=[(1,)], row_count=1),
    )

    result = runner.evaluate_one(_sample(), {}, model=object())

    assert result.ex is True
    assert result.failure_type is None
    assert result.attribution is None
    assert result.attempts[0]["attempt"] == 1
    assert result.attempts[0]["attribution"] is None


def test_evaluate_one_keeps_raw_output_at_truncation_boundary(monkeypatch):
    raw = "x" * runner.MAX_RAW_CHARS
    monkeypatch.setattr(
        runner,
        "generate_sql",
        lambda question, model, customer_unique_id=None, business_semantics=False: Generation(
            sql="SELECT 1", raw=raw, latency_s=0.01
        ),
    )
    monkeypatch.setattr(
        runner,
        "execute_sql",
        lambda sql: SandboxResult(ok=True, columns=["n"], rows=[(1,)], row_count=1),
    )

    result = runner.evaluate_one(_sample(), {}, model=object())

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

    monkeypatch.setattr(runner, "execute_sql", fake_execute)
    cache: dict[str, SandboxResult] = {}

    first = runner._cached_execute(cache, "SELECT 1")
    second = runner._cached_execute(cache, "SELECT 1")

    assert first is cached
    assert second is cached
    assert calls == ["SELECT 1"]
    assert cache == {"SELECT 1": cached}


def _item(failure_type: str | None = None, label: str | None = None) -> runner.EvalItem:
    return runner.EvalItem(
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

    summary = runner.summarize(results)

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
    attempt = runner._build_attempt(2, "SELECT 1", "SELECT 1", None, False, 0.1)

    assert attempt["attempt"] == 2


def test_to_record_attribution_comes_from_first_attempt():
    result = runner.EvalItem(
        id="case",
        question="问题",
        gold_sql="SELECT 1",
        attribution=Attribution(label="wrong_table", failure_type="semantic"),
        attempts=[
            _attempt_record(1, ex=False, failure_type="semantic", label="wrong_filter")
        ],
    )

    record = runner._to_record(1, _sample(), result)

    assert record["attribution"]["label"] == "wrong_filter"
    assert record["first_attempt"] == result.attempts[0]


def test_to_record_counts_all_attempts():
    result = runner.EvalItem(
        id="case",
        question="问题",
        gold_sql="SELECT 1",
        attempts=[
            _attempt_record(1, ex=False, failure_type="semantic", label="wrong_table"),
            _attempt_record(2, ex=True),
        ],
    )

    record = runner._to_record(1, _sample(), result)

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

    record = runner._to_record(
        1,
        sample,
        runner.EvalItem(id="clear_001", question="问题", gold_sql="SELECT 1"),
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

    record = runner._to_record(
        1,
        sample,
        runner.EvalItem(id="clear_001", question="问题", gold_sql="SELECT 1"),
    )

    assert record["sample"]["scope"] == "customer"
    assert record["sample"]["customer_unique_id"] == "abc123"


def test_evaluate_one_copies_expected_error(monkeypatch):
    monkeypatch.setattr(
        runner,
        "generate_sql",
        lambda question, model, customer_unique_id=None, business_semantics=False: Generation(sql="SELECT 1", raw="SELECT 1", latency_s=0.01),
    )
    monkeypatch.setattr(
        runner,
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

    result = runner.evaluate_one(sample, {}, model=object())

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
    result = runner.EvalItem(
        id="edge_001",
        question="问题",
        gold_sql="SELECT 1",
        error_code="column_not_found",
    )

    record = runner._to_record(1, sample, result)
    assert record["sample"]["expected_error"] == "column_not_found"
    assert record["final"]["expected_error_hit"] is True

    result.error_code = "syntax_error"
    record = runner._to_record(1, sample, result)
    assert record["final"]["expected_error_hit"] is False

    clear_sample = _sample()
    clear_result = runner.EvalItem(
        id="clear_001", question="问题", gold_sql="SELECT 1", error_code="syntax_error"
    )
    record = runner._to_record(1, clear_sample, clear_result)
    assert record["sample"]["expected_error"] is None
    assert record["final"]["expected_error_hit"] is None


def test_summarize_reports_expected_error_and_attribution_slices():
    hit = runner.EvalItem(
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
    miss = runner.EvalItem(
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
    semantic = runner.EvalItem(
        id="clear_1",
        question="问题",
        gold_sql="SELECT 1",
        category="clear",
        operators=("sum",),
        attempts=[
            _attempt_record(1, ex=False, failure_type="semantic", label="wrong_filter")
        ],
    )

    summary = runner.summarize([hit, miss, semantic])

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
    recovered = runner.EvalItem(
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
    still_failing = runner.EvalItem(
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

    summary = runner.summarize([recovered, still_failing])

    assert summary["ex"] == 1
    assert summary["ex_rate"] == 0.5
    assert summary["failure_types"] == {"semantic": 2}
    assert summary["semantic_failures"] == 2
    assert summary["semantic_errors"] == {"wrong_table": 1, "wrong_filter": 1}
    assert summary["attribution"] == {"wrong_table": 1, "wrong_filter": 1}
    assert summary["final_failure_types"] == {"execution": 1}


def test_summarize_groups_by_scope():
    global_item = runner.EvalItem(
        id="global_1",
        question="问题",
        gold_sql="SELECT 1",
        execution_ok=True,
        ex=True,
    )
    customer_item = runner.EvalItem(
        id="customer_1",
        question="问题",
        gold_sql="SELECT 1",
        scope="customer",
        execution_ok=True,
        ex=False,
    )

    summary = runner.summarize([global_item, customer_item])

    assert summary["by_scope"] == {
        "customer": {
            "total": 1,
            "execution_ok": 1,
            "execution_rate": 1.0,
            "ex": 0,
            "ex_rate": 0.0,
        },
        "global": {
            "total": 1,
            "execution_ok": 1,
            "execution_rate": 1.0,
            "ex": 1,
            "ex_rate": 1.0,
        },
    }


def test_summarize_counts_ambiguous_intent():
    item = runner.EvalItem(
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

    summary = runner.summarize([item])

    assert summary["ambiguous_intent_hits"] == 1
    assert summary["semantic_errors"] == {"ambiguous_intent": 1}


def test_summarize_reports_ex_rate_excluding_llm_errors():
    ok = runner.EvalItem(
        id="ok", question="问题", gold_sql="SELECT 1", execution_ok=True, ex=True
    )
    failed = runner.EvalItem(
        id="fail", question="问题", gold_sql="SELECT 1", execution_ok=True
    )
    llm = runner.EvalItem(
        id="llm",
        question="问题",
        gold_sql="SELECT 1",
        error_code="llm_error: TimeoutError",
    )

    summary = runner.summarize([ok, failed, llm])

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
    item = runner.EvalItem(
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

    record = runner._to_record(1, sample, item)
    restored = runner.item_from_record(record)

    assert restored.scope == "customer"
    assert restored.category == "clear"
    assert restored.split == "dev"
    assert restored.execution_ok is True
    assert restored.ex is False
    assert restored.attribution is not None
    assert restored.attribution.label == "wrong_filter"
    assert runner.summarize([restored])["semantic_errors"] == {"wrong_filter": 1}


def test_evaluate_file_resume_skips_completed_samples(monkeypatch, tmp_path):
    calls: list[str] = []

    def fake_generate(question, model, customer_unique_id=None, business_semantics=False):
        calls.append(question)
        return Generation(sql="SELECT 1", raw="SELECT 1", latency_s=0.01)

    _patch_pipeline(monkeypatch)
    monkeypatch.setattr(runner, "RunRecorder", RealRunRecorder)
    monkeypatch.setattr(runner, "generate_sql", fake_generate)
    path = _write_dataset(tmp_path, splits=("dev", "dev"))
    run_dir = tmp_path / "run"

    first = runner.evaluate_file(
        path, limit=1, split="dev", stage="m0", save=True, run_dir=run_dir
    )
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
