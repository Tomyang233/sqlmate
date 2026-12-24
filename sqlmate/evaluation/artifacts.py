"""评测运行产物落盘。

每次运行生成一个目录，并在 runs/ 下维护横向索引：

    artifacts/runs/{run_id}/     # 时间_stage_split条数_模型_数据集短哈希
        run.json        # 运行元信息与状态
        items.jsonl     # 逐题记录，追加写
        summary.json    # 汇总指标
        failures.md     # 失败清单，便于人工归因
    artifacts/runs/index.md      # 所有 run 的 stage / split / EX / 状态索引

设计约束：
- 只记录可公开的元信息，密钥与 .env 内容绝不落盘；
- 不保存完整结果集，只保存结果摘要与行数，复核时用 gold_sql 重跑；
- items 采用 attempts 数组，每个 attempt 记录首轮 SQL、错误码与归因结果，
  为后续澄清 / 自修复预留扩展空间。
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlparse

from ..agent.business_semantics import (
    BUSINESS_SEMANTICS_VERSION,
    business_semantics_hash,
)
from ..agent.generate import SYSTEM_PROMPT
from sqlmate.agent.repair.protocol import (
    MAX_REPAIRS,
    REPAIR_LOOP_VERSION,
    repair_prompt_hash,
)
from ..execution.sandbox import DEFAULT_MAX_ROWS, DEFAULT_TIMEOUT_MS
from ..execution.schema import render_schema
from ..agent.memory_trace import memory_run_config
from ..settings import PROJECT_ROOT, Settings, get_settings
from .dataset.dataset import content_sha256
from .dataset.dataset import EvalSample

SCHEMA_VERSION = 1
MANIFEST_PATH = PROJECT_ROOT / "data" / "manifest.md"

INDEX_HEADER = """# 运行索引

> 每轮评测结束时自动更新，同一 run_id（续跑）会覆盖原行；仅保留最近一轮的状态。
> 2026-12-08 之前的目录为旧命名，其 stage 可能沿用历史标签（如 30 条冒烟也标 `m0`），
> 以 `docs/history.md` 的说明为准。
> 报告用 `uv run python scripts/report_run.py <run_dir>` 生成。

| run_id | stage | split | 样本数 | 模型 | EX | 执行率 | 状态 | 完成时间 |
| --- | --- | --- | ---: | --- | ---: | ---: | --- | --- |"""


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def result_hash(columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    """对结果集内容做与行序无关的摘要。"""
    payload = {
        "columns": list(columns),
        "rows": sorted(repr(row) for row in rows),
    }
    return sha256_text(json.dumps(payload, ensure_ascii=False, sort_keys=True))[:16]


def _iso_now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _relative(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


def _slug(text: str) -> str:
    cleaned = "".join(char.lower() if char.isalnum() else "-" for char in text)
    return "-".join(part for part in cleaned.split("-") if part)[:40] or "unknown"


def _dependency_versions() -> dict[str, str | None]:
    versions: dict[str, str | None] = {}
    for name in ("langchain", "langchain-openai", "langchain-core", "sqlglot", "psycopg"):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
    return versions


def _safe_model_name(settings: Settings) -> str:
    try:
        return settings.model_for("sql")
    except ValueError:
        return "unknown"


def _write_json(path: Path, data: Any) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )


def _load_records(path: Path) -> list[dict[str, Any]]:
    """读取 items.jsonl；中断残留的半行直接停止，保留前面完整记录。"""
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            break
        if isinstance(record, dict):
            records.append(record)
    return records


def _first_attempt(record: dict[str, Any]) -> dict[str, Any] | None:
    attempts = record.get("attempts")
    if not isinstance(attempts, list) or not attempts:
        return None
    first = attempts[0]
    return first if isinstance(first, dict) else None


def _first_attempt_attribution(record: dict[str, Any]) -> dict[str, Any]:
    """失败清单按首轮归因分组，保证自修复不会掩盖首轮错误。"""
    attempt = _first_attempt(record)
    if attempt is not None:
        attribution = attempt.get("attribution")
        if isinstance(attribution, dict):
            return attribution
    attribution = record.get("attribution")
    return attribution if isinstance(attribution, dict) else {}


def _resolve_clarify_meta(clarify: bool, max_turns: int) -> dict[str, Any]:
    """构造 run.json 的 clarify 配置块。

    关闭时直接返回全 None 形状，**不导入澄清栈**，让 M0 / M1 / A0 / A1 单轮 run
    与澄清模块完全解耦；开启时按需导入 ``clarify_eval``，锁定版本与 hash；
    适配器只依赖结果契约与记录转换，不再反向依赖 ``runner``。
    """
    if not clarify:
        return {
            "enabled": False,
            "max_turns": None,
            "loop_version": None,
            "eval_version": None,
            "simulator_version": None,
            "protocol_version": None,
            "protocol_hash": None,
            "intent_mapping_version": None,
            "intent_mapping_hash": None,
        }
    from .clarify.clarify_eval import clarify_run_meta

    return clarify_run_meta(True, max_turns)


def _resolve_repair_meta(repair: bool, max_repairs: int) -> dict[str, Any]:
    """构造 run.json 的 M3 配置块，并让旧单轮 run 按关闭状态兼容续跑。"""
    if not repair:
        return {
            "enabled": False,
            "max_repairs": None,
            "loop_version": None,
            "prompt_hash": None,
        }
    if max_repairs < 1:
        raise ValueError("max_repairs 必须 >= 1")
    return {
        "enabled": True,
        "max_repairs": max_repairs,
        "loop_version": REPAIR_LOOP_VERSION,
        "prompt_hash": repair_prompt_hash(),
    }


def _build_meta(
    run_id: str,
    dataset_path: Path,
    sample_count: int,
    stage: str,
    split: str | None,
    limit: int | None,
    business_semantics: bool,
    settings: Settings,
    fast_size: int | None = None,
    fast_seed: int = 42,
    clarify: bool = False,
    max_turns: int = 2,
    repair: bool = False,
    max_repairs: int = MAX_REPAIRS,
) -> dict[str, Any]:
    dsn = urlparse(settings.sqlmate_dsn)
    llm_host = urlparse(settings.llm_base_url).hostname or ""
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "stage": stage,
        "history": "running",
        "started_at": _iso_now(),
        "finished_at": None,
        "dataset": {
            "path": _relative(dataset_path),
            "sha256": sha256_file(dataset_path),
            # 内容规范化哈希：文件重打包（如 test 移出仓库）后仍可证明样本内容未变
            "content_sha256": content_sha256(dataset_path),
            "sample_count": sample_count,
            "split": split,
            "limit": limit,
            # 两层评测第一层：非空表示本 run 只跑了固定分层小切片，非全量
            "fast_slice": (
                {"size": fast_size, "seed": fast_seed}
                if fast_size is not None
                else None
            ),
        },
        "model": {
            "name": _safe_model_name(settings),
            "base_url": llm_host,
            "temperature": settings.llm_temperature,
            "seed": settings.llm_seed,
            "enable_thinking": settings.llm_enable_thinking,
            "thinking_style": settings.llm_thinking_style,
            "max_tokens": settings.llm_max_tokens,
            "timeout": settings.llm_timeout,
            "max_retries": settings.llm_max_retries,
        },
        "database": {
            "host": dsn.hostname,
            "port": dsn.port,
            "name": dsn.path.lstrip("/") if dsn.path else None,
            "statement_timeout_ms": DEFAULT_TIMEOUT_MS,
            "max_rows": DEFAULT_MAX_ROWS,
            "manifest_sha256": sha256_file(MANIFEST_PATH) if MANIFEST_PATH.exists() else None,
        },
        "code": {
            "python": platform.python_version(),
            "dependencies": _dependency_versions(),
            "schema_hash": sha256_text(render_schema()),
            "system_prompt_hash": sha256_text(SYSTEM_PROMPT),
            # 关闭口径注入时为 None，用于区分 A0 可复现 prompt 与 A1 口径组
            "business_semantics_hash": business_semantics_hash() if business_semantics else None,
            "business_semantics_version": BUSINESS_SEMANTICS_VERSION if business_semantics else None,
        },
        "usage": {"input_tokens": None, "output_tokens": None, "total_tokens": None},
        # M2 澄清编排配置；单轮 run 为 enabled=False 全 None，续跑时逐项校验
        "clarify": _resolve_clarify_meta(clarify, max_turns),
        # M3 自修复配置；当前先冻结协议元数据，执行循环在后续检查点接入
        "repair": _resolve_repair_meta(repair, max_repairs),
    }


class RunRecorder:
    """管理单次运行产物的写入与状态流转。"""

    def __init__(self, run_dir: Path, meta: dict[str, Any]) -> None:
        self.run_dir = run_dir
        self.meta = meta
        self.records: list[dict[str, Any]] = []

    @classmethod
    def create(
        cls,
        *,
        dataset_path: str | Path,
        samples: Sequence[EvalSample],
        stage: str = "diag",  # diag=诊断/冒烟；阶段基线需显式传 m0/m1/m2/m3
        split: str | None = None,
        limit: int | None = None,
        run_dir: str | Path | None = None,
        resume: bool = False,
        business_semantics: bool = False,
        fast_size: int | None = None,
        fast_seed: int = 42,
        clarify: bool = False,  # M2 澄清编排开关；默认关闭保持 M0/M1 单轮行为
        max_turns: int = 2,  # 澄清最大轮次；仅 clarify=True 时生效
        repair: bool = False,  # M3 自修复开关；默认关闭保持单轮行为
        max_repairs: int = MAX_REPAIRS,  # 最大修复轮数；仅 repair=True 时生效
        root: str | Path | None = None,
        settings: Settings | None = None,
        knowledge: dict[str, Any] | None = None,
        rag_pair_id: str | None = None,
        planning: dict[str, Any] | None = None,
        planning_pair_id: str | None = None,
    ) -> "RunRecorder":
        resolved_settings = settings or get_settings()
        planning = planning if planning is not None else {"enabled": False}
        dataset = Path(dataset_path)
        dataset_hash = sha256_file(dataset)
        timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        # 目录名带上判定条件：时间_stage_split条数_模型_数据集短哈希，便于人工核验
        base_id = (
            f"{timestamp}_{_slug(stage)}_{split or 'all'}{len(samples)}_"
            f"{_slug(_safe_model_name(resolved_settings))}_{dataset_hash[:6]}"
        )

        if run_dir is not None:
            target = Path(run_dir)
            run_id = target.name
            if not resume and (target / "items.jsonl").exists():
                raise ValueError(
                    f"{target} 已有 items.jsonl：续跑请用 --resume，重新评测请换目录"
                )
        else:
            target_root = Path(root) if root is not None else resolved_settings.artifacts_dir
            target = target_root / base_id
            suffix = 1
            while target.exists():
                suffix += 1
                target = target_root / f"{base_id}-{suffix}"
            run_id = target.name

        if resume:
            meta_path = target / "run.json"
            if not meta_path.exists():
                raise ValueError(f"{target} 缺少 run.json，无法续跑")
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            memory = meta.get("memory", {"enabled": False})
            if memory != {"enabled": False} and memory != memory_run_config():
                raise ValueError("Memory 开关或契约与 run.json 不一致，不能续跑")
            if meta.get("planning_pair_id") != planning_pair_id:
                raise ValueError("规划配对计划与 run.json 不一致，不能续跑")
            if planning_pair_id is not None and meta.get("planning_pair_fast_model") != resolved_settings.model_for("fast"):
                raise ValueError("规划配对的 fast 模型与 run.json 不一致，不能续跑")
            if meta.get("planning", {"enabled": False}) != planning:
                raise ValueError("规划开关、契约版本或预算与 run.json 不一致，不能续跑")
            if meta.get("rag_pair_id") != rag_pair_id:
                raise ValueError("配对计划与 run.json 不一致，不能续跑")
            if meta.get("knowledge") != knowledge:
                raise ValueError("RAG 索引或检索配置与 run.json 不一致，不能续跑")
            expected_hash = (meta.get("dataset") or {}).get("sha256")
            if expected_hash != dataset_hash:
                raise ValueError("数据集内容与 run.json 不一致，不能续跑")
            if meta.get("stage") != stage:
                raise ValueError(
                    f"stage 与 run.json 不一致：{meta.get('stage')!r} != {stage!r}"
                )
            expected_semantics_hash = business_semantics_hash() if business_semantics else None
            recorded_semantics_hash = (meta.get("code") or {}).get("business_semantics_hash")
            if recorded_semantics_hash != expected_semantics_hash:
                raise ValueError(
                    "业务口径开关与 run.json 不一致，不能续跑："
                    f"{recorded_semantics_hash!r} != {expected_semantics_hash!r}"
                )
            expected_fast = (
                {"size": fast_size, "seed": fast_seed}
                if fast_size is not None
                else None
            )
            recorded_fast = (meta.get("dataset") or {}).get("fast_slice")
            if recorded_fast != expected_fast:
                raise ValueError(
                    "fast 切片配置与 run.json 不一致，不能续跑："
                    f"{recorded_fast!r} != {expected_fast!r}"
                )
            # 澄清配置逐项校验：开关 / 轮次 / 协议与意图映射的版本及 hash 必须一致，
            # 否则续跑会把不同协议的轨迹混进同一 run（改协议必须另起 run）。
            expected_clarify = _resolve_clarify_meta(clarify, max_turns)
            recorded_clarify = meta.get("clarify") or {}
            recorded_enabled = bool(recorded_clarify.get("enabled"))
            if recorded_enabled != expected_clarify["enabled"]:
                raise ValueError(
                    "澄清开关与 run.json 不一致，不能续跑："
                    f"{recorded_enabled!r} != {expected_clarify['enabled']!r}"
                )
            if expected_clarify["enabled"]:
                for key in (
                    "max_turns",
                    "loop_version",
                    "eval_version",
                    "simulator_version",
                    "protocol_version",
                    "protocol_hash",
                    "intent_mapping_version",
                    "intent_mapping_hash",
                ):
                    if recorded_clarify.get(key) != expected_clarify[key]:
                        raise ValueError(
                            f"澄清配置与 run.json 不一致（{key}），不能续跑："
                            f"{recorded_clarify.get(key)!r} != {expected_clarify[key]!r}"
                        )
            # M3 配置逐项校验；旧 run 没有 repair 块时按默认关闭处理。
            expected_repair = _resolve_repair_meta(repair, max_repairs)
            recorded_repair = meta.get("repair") or {}
            recorded_repair_enabled = bool(recorded_repair.get("enabled"))
            if recorded_repair_enabled != expected_repair["enabled"]:
                raise ValueError(
                    "自修复开关与 run.json 不一致，不能续跑："
                    f"{recorded_repair_enabled!r} != {expected_repair['enabled']!r}"
                )
            if expected_repair["enabled"]:
                for key in ("max_repairs", "loop_version", "prompt_hash"):
                    if recorded_repair.get(key) != expected_repair[key]:
                        raise ValueError(
                            f"自修复配置与 run.json 不一致（{key}），不能续跑："
                            f"{recorded_repair.get(key)!r} != {expected_repair[key]!r}"
                        )
            meta["history"] = "running"
            meta["finished_at"] = None
            meta.pop("error", None)
            meta["dataset"]["sample_count"] = len(samples)
            meta["dataset"]["split"] = split
            meta["dataset"]["limit"] = limit
            meta["dataset"]["fast_slice"] = expected_fast
            meta["clarify"] = expected_clarify
            meta["repair"] = expected_repair
            recorder = cls(target, meta)
            recorder.records = _load_records(recorder.items_path)
            recorder._write_meta()
            return recorder

        target.mkdir(parents=True, exist_ok=True)
        meta = _build_meta(
            run_id=run_id,
            dataset_path=dataset,
            sample_count=len(samples),
            stage=stage,
            split=split,
            limit=limit,
            business_semantics=business_semantics,
            settings=resolved_settings,
            fast_size=fast_size,
            fast_seed=fast_seed,
            clarify=clarify,
            max_turns=max_turns,
            repair=repair,
            max_repairs=max_repairs,
        )
        meta["memory"] = memory_run_config()
        meta["planning"] = planning
        if planning_pair_id is not None:
            meta["planning_pair_id"] = planning_pair_id
            meta["planning_pair_fast_model"] = resolved_settings.model_for("fast")
        if knowledge is not None:
            meta["knowledge"] = knowledge
        if rag_pair_id is not None:
            meta["rag_pair_id"] = rag_pair_id
        recorder = cls(target, meta)
        recorder._write_meta()
        return recorder

    @property
    def items_path(self) -> Path:
        return self.run_dir / "items.jsonl"

    def _write_meta(self) -> None:
        _write_json(self.run_dir / "run.json", self.meta)

    def record_item(self, record: dict[str, Any]) -> None:
        """追加一条逐题记录并立即落盘，进程中断也不会丢已完成部分。"""
        self.records.append(record)
        with self.items_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            handle.flush()

    def finish(self, summary: dict[str, Any]) -> None:
        summary = dict(summary)
        summary["run_id"] = self.meta["run_id"]
        _write_json(self.run_dir / "summary.json", summary)

        tokens = summary.get("tokens") or {}
        if tokens.get("items"):
            self.meta["usage"] = {
                "input_tokens": tokens.get("input_tokens"),
                "output_tokens": tokens.get("output_tokens"),
                "total_tokens": tokens.get("total_tokens"),
            }

        self._write_failures()
        self.meta["history"] = "completed"
        self.meta["finished_at"] = _iso_now()
        self._write_meta()
        self._update_index(summary)

    def fail(self, exc: BaseException) -> None:
        self.meta["history"] = "failed"
        self.meta["finished_at"] = _iso_now()
        self.meta["error"] = f"{type(exc).__name__}: {exc}"
        self._write_meta()
        self._update_index({})

    def _update_index(self, summary: dict[str, Any]) -> None:
        """维护 artifacts/runs/index.md：完成或失败时更新本 run 对应行。"""
        path = self.run_dir.parent / "index.md"
        rows: list[str] = []
        if path.exists():
            rows = [
                line
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.startswith("| ")
                and not line.startswith("| --- ")
                and not line.startswith("| run_id ")
                and not line.startswith(f"| {self.meta['run_id']} |")
            ]
        dataset = self.meta.get("dataset") or {}
        model = self.meta.get("model") or {}
        ex_rate = summary.get("ex_rate")
        execution_rate = summary.get("execution_rate")
        ex_text = f"{ex_rate * 100:.2f}%" if isinstance(ex_rate, (int, float)) else "—"
        execution_text = (
            f"{execution_rate * 100:.2f}%" if isinstance(execution_rate, (int, float)) else "—"
        )
        rows.append(
            f"| {self.meta['run_id']} | {self.meta.get('stage')} | "
            f"{dataset.get('split') or 'all'} | {dataset.get('sample_count')} | "
            f"{str(model.get('name')).replace('|', '/')} | {ex_text} | {execution_text} | "
            f"{self.meta.get('history')} | {self.meta.get('finished_at') or '—'} |"
        )
        path.write_text(INDEX_HEADER + "\n" + "\n".join(rows) + "\n", encoding="utf-8")

    def _write_failures(self) -> None:
        failed = [record for record in self.records if not record["final"]["ex"]]
        lines = [
            "# 评测失败清单",
            "",
            f"- run_id: {self.meta['run_id']}",
            f"- total: {len(self.records)}",
            f"- failed: {len(failed)}",
            "- basis: first attempt (attempts[0])",
            "",
        ]

        if not failed:
            lines.append("无失败样本。")
        else:
            groups: dict[str, list[dict[str, Any]]] = {}
            for record in failed:
                label = _first_attempt_attribution(record).get("label") or "unattributed"
                groups.setdefault(str(label), []).append(record)

            for label in sorted(groups):
                lines.append(f"## {label} ({len(groups[label])})")
                lines.append("")
                for record in groups[label]:
                    sample = record["sample"]
                    final = record["final"]
                    attempt = _first_attempt(record)
                    attribution = _first_attempt_attribution(record)
                    first_error = attempt.get("error_code") if attempt is not None else None
                    error = first_error or "结果不一致"
                    failure_type = (
                        attribution.get("failure_type")
                        or final.get("failure_type")
                        or "unassigned"
                    )
                    lines.append(f"### {sample['id']}")
                    lines.append("")
                    lines.append(f"- category: {sample.get('category')}")
                    lines.append(f"- question: {sample.get('question')}")
                    semantics = sample.get("semantics") or []
                    if semantics:
                        lines.append("- gold_semantics:")
                        for note in semantics:
                            lines.append(
                                f"  - [{note.get('dimension')}] {note.get('assumption')}"
                            )
                    if sample.get("expected_error"):
                        lines.append(f"- expected_error: {sample['expected_error']}")
                        lines.append(
                            f"- expected_error_hit: {final.get('expected_error_hit')}"
                        )
                    lines.append(f"- failure_type: {failure_type}")
                    lines.append(f"- error: {error}")
                    if attempt is not None and attempt.get("ex") != final.get("ex"):
                        lines.append(f"- first_attempt_ex: {attempt.get('ex')}")
                    if final.get("error_code") and final.get("error_code") != first_error:
                        lines.append(f"- final_error: {final['error_code']}")
                    if attribution.get("detail"):
                        lines.append(f"- attribution: {attribution['detail']}")
                    evidence = attribution.get("evidence")
                    if evidence:
                        lines.append(
                            f"- evidence: `{json.dumps(evidence, ensure_ascii=False, default=str)}`"
                        )
                    lines.append("")
                    lines.append("预测 SQL：")
                    lines.append("")
                    lines.append("```sql")
                    lines.append(final.get("sql") or "")
                    lines.append("```")
                    lines.append("")
                    lines.append("gold SQL：")
                    lines.append("")
                    lines.append("```sql")
                    lines.append(record["gold"]["sql"])
                    lines.append("```")
                    lines.append("")

        (self.run_dir / "failures.md").write_text("\n".join(lines), encoding="utf-8")
