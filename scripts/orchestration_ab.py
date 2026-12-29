#!/usr/bin/env python3
"""阶段 7.3 双实现 A/B：内存会话 vs 图 + PG checkpointer（只用 dev 样本）。

用法：
    SESSION_DSN='postgresql://olist_session:<口令>@127.0.0.1:5432/olist?options=-csearch_path%3Dsession_state' \
        uv run python scripts/orchestration_ab.py --limit 10

设计（见 docs/plan.md 阶段 7.3 第 5 条、docs/decisions/d16.md）：
- 只跑 dev 样本，显式拒绝 test；不读取 gold、不计算 EX，graph 结果不作 EX 依据；
- 两个实现都按在线入口口径（同一沙箱超时 / 行数上限）各跑一遍：
  内存侧是单请求回调式 ``run_clarification``，图侧是 ``run_question`` +
  ``resume_question``（真实 PG checkpointer，跨请求恢复）；
- 作答脚本化：固定选协议默认项，不改模型、提示词与口径；
- 记录依赖版本、样本量、会话恢复正确率、行为等价性、P95 延迟与 token；
- 产物写 ``artifacts/ab/``，不进 ``artifacts/runs/`` 正式索引。
"""

from __future__ import annotations

import sys
from pathlib import Path

# 脚本直跑时 sys.path[0] 是 scripts/，需把项目根加入才能 import sqlmate。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import importlib.metadata as metadata
import json
import platform
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal, cast

from sqlmate.agent.clarify.loop import ClarifyResult, run_clarification
from sqlmate.agent.clarify.protocol import ClarificationQuestion, ClarificationSlot, build_question
from sqlmate.evaluation.dataset.dataset import EvalSample, load_samples
from sqlmate.settings import PROJECT_ROOT, Settings, get_settings
from sqlmate.web.sessions.session_graph import GraphOutcome, resume_question, run_question

DEFAULT_GOLD = PROJECT_ROOT / "data" / "eval" / "dev.json"
OUT_DIR = PROJECT_ROOT / "artifacts" / "ab"
DEPENDENCIES = ("langgraph", "langgraph-checkpoint", "langgraph-checkpoint-postgres")


@dataclass(frozen=True)
class SideRun:
    """一侧实现的单样本结果。"""

    result: ClarifyResult | None
    elapsed_s: float
    resumed: bool = False
    option_id: str | None = None
    error: str | None = None

    @property
    def tokens(self) -> int:
        if self.result is None:
            return 0
        return _result_tokens(self.result)


def _scripted_answer(question: ClarificationQuestion) -> str:
    """脚本化作答：固定选协议默认项，保证两侧输入一致、可复现。"""
    return question.default_option_id


def _result_tokens(result: ClarifyResult) -> int:
    return sum(int((turn.tokens or {}).get("total_tokens") or 0) for turn in result.turns)


def _signature(result: ClarifyResult) -> tuple[Any, ...]:
    """行为等价性口径：终态 SQL、轮次、终止原因与状态轨迹。"""
    return (
        result.final_sql,
        result.final_turn,
        result.terminated_reason,
        tuple(turn.sql for turn in result.turns),
        tuple(turn.answer for turn in result.turns),
        tuple(turn.execution_ok for turn in result.turns),
        tuple(turn.error_code for turn in result.turns),
        tuple(phase.value for phase in result.state_history),
    )


def _first_turn_matches(memory: ClarifyResult, graph: ClarifyResult) -> bool:
    """首轮 SQL 与 token 一致，说明恢复没有重跑检测 / 首轮生成。"""
    if not memory.turns or not graph.turns:
        return False
    return (
        memory.turns[0].sql == graph.turns[0].sql
        and memory.turns[0].tokens == graph.turns[0].tokens
    )


def p95(values: list[float]) -> float | None:
    """最近秩 P95；样本为空时返回 None，不臆造 0。"""
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, int(len(ordered) * 0.95 + 0.999999) - 1)
    return round(ordered[min(index, len(ordered) - 1)], 3)


def _run_memory(settings: Settings, sample: EvalSample) -> SideRun:
    started = time.perf_counter()
    try:
        result = run_clarification(
            sample.question,
            answer_callback=_scripted_answer,
            business_semantics=True,
            customer_unique_id=sample.customer_unique_id,
            statement_timeout_ms=settings.web_sandbox_timeout_ms,
            max_rows=settings.web_sandbox_max_rows,
        )
    except Exception as exc:
        return SideRun(None, time.perf_counter() - started, error=_describe(exc))
    return SideRun(result, time.perf_counter() - started)


def _run_graph(settings: Settings, sample: EvalSample, session_id: str) -> SideRun:
    started = time.perf_counter()
    try:
        outcome: GraphOutcome = run_question(
            settings, session_id, sample.question, sample.customer_unique_id
        )
        if outcome.result is not None:
            return SideRun(outcome.result, time.perf_counter() - started)
        pending = outcome.pending
        if pending is None:
            return SideRun(
                None, time.perf_counter() - started, error="首问既无结果也无待作答问题"
            )
        # 图实现的中断点只承载协议槽位，"customer" 只出现在内存实现的演示会话里。
        option_id = build_question(cast(ClarificationSlot, pending.slot)).default_option_id
        resumed = resume_question(settings, session_id, pending.slot, option_id)
    except Exception as exc:
        return SideRun(None, time.perf_counter() - started, error=_describe(exc))
    return SideRun(
        resumed.result,
        time.perf_counter() - started,
        resumed=True,
        option_id=option_id,
    )


def _describe(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


def _dependency_versions() -> dict[str, str]:
    versions: dict[str, str] = {"python": platform.python_version()}
    for name in DEPENDENCIES:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = "not-installed"
    return versions


def _model_meta(settings: Settings) -> dict[str, Any]:
    def name(role: Literal["sql", "fast"]) -> str:
        try:
            return settings.model_for(role)
        except ValueError:
            return "unconfigured"

    return {
        "sql": name("sql"),
        "fast": name("fast"),
        "temperature": settings.llm_temperature,
        "seed": settings.llm_seed,
        "enable_thinking": settings.llm_enable_thinking,
    }


def _pair_record(
    sample: EvalSample, memory: SideRun, graph: SideRun
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "sample_id": sample.id,
        "category": sample.category,
        "memory": {
            "elapsed_s": round(memory.elapsed_s, 3),
            "tokens": memory.tokens,
            "final_turn": memory.result.final_turn if memory.result else None,
            "terminated_reason": memory.result.terminated_reason if memory.result else None,
            "error": memory.error,
        },
        "graph": {
            "elapsed_s": round(graph.elapsed_s, 3),
            "tokens": graph.tokens,
            "resumed": graph.resumed,
            "option_id": graph.option_id,
            "final_turn": graph.result.final_turn if graph.result else None,
            "terminated_reason": graph.result.terminated_reason if graph.result else None,
            "error": graph.error,
        },
    }
    if memory.result is None or graph.result is None:
        record["equivalent"] = False
        record["recovery_ok"] = False
        record["first_turn_reused"] = False
        return record
    record["equivalent"] = _signature(memory.result) == _signature(graph.result)
    record["first_turn_reused"] = _first_turn_matches(memory.result, graph.result)
    record["recovery_ok"] = record["equivalent"] and (
        record["first_turn_reused"] or not graph.resumed
    )
    return record


def _rate(records: list[dict[str, Any]], key: str) -> float | None:
    runs = [record for record in records if record["memory"]["error"] is None
            and record["graph"]["error"] is None]
    if not runs:
        return None
    return round(sum(1 for record in runs if record[key]) / len(runs), 4)


def build_report(
    settings: Settings,
    samples: list[EvalSample],
    records: list[dict[str, Any]],
    *,
    category: str | None = None,
) -> dict[str, Any]:
    latencies_memory = [
        record["memory"]["elapsed_s"]
        for record in records
        if record["memory"]["error"] is None
    ]
    latencies_graph = [
        record["graph"]["elapsed_s"]
        for record in records
        if record["graph"]["error"] is None
    ]
    return {
        "protocol": "stage7.3-online-session-ab",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "split": "dev",
        "category": category,
        "sample_count": len(samples),
        "sample_ids": [sample.id for sample in samples],
        "scripted_answer": "protocol default option（固定默认项，不读 gold）",
        "dependencies": _dependency_versions(),
        "model": _model_meta(settings),
        "equivalence_rate": _rate(records, "equivalent"),
        "recovery_correct_rate": _rate(records, "recovery_ok"),
        "first_turn_reuse_rate": _rate(records, "first_turn_reused"),
        "p95_latency_s": {
            "memory": p95(latencies_memory),
            "graph": p95(latencies_graph),
        },
        "tokens": {
            "memory_total": sum(record["memory"]["tokens"] for record in records),
            "graph_total": sum(record["graph"]["tokens"] for record in records),
        },
        "per_sample": records,
        "boundary": (
            "仅 dev 样本、脚本化作答；不计算 EX，graph 结果不作 EX 依据；"
            "产物只记非敏感元信息与逐题终态摘要"
        ),
    }


def _select_samples(
    path: Path, limit: int | None, category: str | None = None
) -> list[EvalSample]:
    samples = [sample for sample in load_samples(path) if sample.split == "dev"]
    if category is not None:
        samples = [sample for sample in samples if sample.category == category]
    if not samples:
        raise SystemExit(f"{path} 中没有符合条件的 dev 样本")
    if limit is not None:
        samples = samples[:limit]
    return samples


def _print_summary(report: dict[str, Any]) -> None:
    print(f"样本量：{report['sample_count']}（dev）")
    for key in ("equivalence_rate", "recovery_correct_rate", "first_turn_reuse_rate"):
        value = report[key]
        print(f"{key}: {'n/a' if value is None else f'{value:.2%}'}")
    p95_latency = report["p95_latency_s"]
    print(f"P95 延迟：memory={p95_latency['memory']}s graph={p95_latency['graph']}s")
    tokens = report["tokens"]
    print(f"token：memory={tokens['memory_total']} graph={tokens['graph_total']}")
    failed = [
        record["sample_id"]
        for record in report["per_sample"]
        if record["memory"]["error"] or record["graph"]["error"]
    ]
    if failed:
        print(f"运行异常样本（不计入比率）：{', '.join(failed)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="阶段 7.3 双实现 A/B（仅 dev 样本）")
    parser.add_argument("--file", type=Path, default=DEFAULT_GOLD, help="gold 样本 JSON")
    parser.add_argument("--limit", type=int, default=10, help="只跑前 N 条 dev 样本")
    parser.add_argument(
        "--category",
        default=None,
        help="只跑指定类别（如 ambiguous），用于覆盖澄清恢复路径",
    )
    parser.add_argument(
        "--split", default="dev", help="只允许 dev；test 封存，禁止用于 A/B"
    )
    parser.add_argument("--out", type=Path, default=None, help="报告输出路径")
    args = parser.parse_args(argv)

    if args.split != "dev":
        raise SystemExit("A/B 只允许 dev 样本：test 集封存，不得用于调优或对比")
    settings = get_settings()
    if not settings.session_dsn:
        raise SystemExit("未配置 SESSION_DSN，图侧不可用（需 olist_session 账号与会话表）")

    samples = _select_samples(args.file, args.limit, args.category)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    records: list[dict[str, Any]] = []
    for sample in samples:
        session_id = f"ab{stamp}{sample.id}".replace("_", "-")[:64]
        memory = _run_memory(settings, sample)
        graph = _run_graph(settings, sample, session_id)
        record = _pair_record(sample, memory, graph)
        records.append(record)
        print(
            f"{sample.id} equivalent={record['equivalent']} "
            f"resumed={record['graph']['resumed']} "
            f"memory={record['memory']['elapsed_s']}s graph={record['graph']['elapsed_s']}s"
        )

    report = build_report(settings, samples, records, category=args.category)
    tag = args.category or "dev"
    out = args.out or OUT_DIR / f"{stamp}_ab_{tag}{len(samples)}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    _print_summary(report)
    print(f"报告：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
