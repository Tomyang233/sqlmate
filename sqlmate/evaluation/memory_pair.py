"""冻结的 dev Memory 配对规格、限字段产物和离线计分。"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import asdict
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, NonNegativeInt

from sqlmate.agent.memory_trace import (
    DecisionReason, DecisionStatus, MemoryDecision, PreferenceCategory, memory_run_config,
)
from sqlmate.evaluation.adjudication.compare import compare_result_sets
from sqlmate.evaluation.artifacts import sha256_text
from sqlmate.execution.sandbox import SandboxResult
from sqlmate.settings import PROJECT_ROOT

PLAN_PATH = PROJECT_ROOT / "data/eval/memory-pair-dev-v1.json"
PLAN_SHA256 = "5b13cfa6e37b4869c76c90fdfa2cc727522b4009ccde4a78612fed7c34a5b83c"
STAGE = "v2-memory"
SANDBOX_MAX_ROWS = 1000
SANDBOX_TIMEOUT_MS = 5000
Layer = Literal["reusable", "miss", "explicit_conflict", "deleted", "cross_user"]
Arm = Literal["off", "on"]
Mode = Literal["postgresql", "test_double"]
LAYERS = ("reusable", "miss", "explicit_conflict", "deleted", "cross_user")
_USER = Literal["A", "B"]


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Preference(_Frozen):
    key: Literal["time_range", "preferred_customer"]
    value: Literal["rolling_30d", "A", "B"]


class Order(_Frozen):
    id: str
    owner: _USER
    purchased_at: str
    status: Literal["delivered"]


class Case(_Frozen):
    id: str
    layer: Layer
    owner: _USER
    reader: _USER
    preference: Preference | None
    delete: bool
    question: str
    answer: str | None
    gold_orders: list[str]
    gold_customer: _USER
    candidate_off: Literal[1, 2]
    candidate_on: Literal[1, 2]
    status_on: DecisionStatus
    should_ask: bool


class Plan(_Frozen):
    version: Literal[1]
    split: Literal["dev"]
    users: list[_USER]
    orders: list[Order]
    cases: list[Case]


def load_plan() -> Plan:
    content = PLAN_PATH.read_text(encoding="utf-8")
    if sha256_text(content) != PLAN_SHA256:
        raise ValueError("冻结的 dev 配对快照不匹配")
    plan = Plan.model_validate_json(content)
    orders = {order.id: order.owner for order in plan.orders}
    if plan.users != ["A", "B"] or len(orders) != len(plan.orders):
        raise ValueError("冻结用户或数据快照无效")
    if len({case.id for case in plan.cases}) != len(plan.cases) or {case.layer for case in plan.cases} != set(LAYERS):
        raise ValueError("冻结题号重复或缺少分层")
    for case in plan.cases:
        allowed = plan.users if case.question.startswith("隔离验收客户订单") else [case.reader]
        if (
            case.gold_customer not in allowed or not case.gold_orders
            or len(set(case.gold_orders)) != len(case.gold_orders)
            or any(orders.get(order) != case.gold_customer for order in case.gold_orders)
        ):
            raise ValueError("冻结 gold 范围无效")
        if case.delete and case.preference is None:
            raise ValueError("删除场景须先确认偏好")
    for order in plan.orders:
        datetime.fromisoformat(order.purchased_at)
    return plan


class DecisionRecord(_Frozen):
    category: PreferenceCategory | None
    status: DecisionStatus
    reason: DecisionReason
    hit: bool | None


class Item(_Frozen):
    id: str
    memory: DecisionRecord | None
    confirmed: bool
    deleted: bool
    preference_visible: bool
    new_session: bool
    clarification_turns: Literal[0, 1]
    final_candidate_ref: Literal[1, 2] | None
    elapsed_ms: NonNegativeInt
    terminal: Literal["completed", "pending_clarification", "query_rejected", "execution_failed"]
    ex: bool

    @property
    def scored_turns(self) -> int:
        return self.clarification_turns if self.ex else 2


def adjudicate(gold: SandboxResult, prediction: SandboxResult | None) -> bool:
    if not gold.ok or gold.truncated or not gold.rows:
        raise ValueError("gold 未完整执行，整次配对无效")
    return bool(
        prediction is not None and prediction.ok and not prediction.truncated
        and compare_result_sets(gold.columns, gold.rows, prediction.columns, prediction.rows).equal
    )


def decision_record(decision: MemoryDecision | None) -> DecisionRecord | None:
    return DecisionRecord(**asdict(decision)) if decision is not None else None


def _metrics(cases: list[Case], items: list[Item]) -> dict[str, Any]:
    clear = [(case, item) for case, item in zip(cases, items, strict=True) if not case.should_ask]
    false_ids = [case.id for case, item in clear if item.clarification_turns]
    count = len(clear)
    return {
        "samples": len(items),
        "turns_observed_mean": round(sum(item.clarification_turns for item in items) / len(items), 4),
        "turns_scored_mean": round(sum(item.scored_turns for item in items) / len(items), 4),
        "completed": sum(item.terminal == "completed" for item in items),
        "ex": sum(item.ex for item in items),
        "ex_rate": round(sum(item.ex for item in items) / len(items), 4),
        "false_clarify": {
            "count": len(false_ids),
            "clear_total": count,
            "ids": false_ids,
            "rate": round(len(false_ids) / count, 4) if count else None,
            "upper_bound": min(1.0, round(3 / count, 4)) if count and not false_ids else None,
            "sample_rule": "冻结 dev 中 should_ask=false 的全量样例",
            "criterion": "Clear 样例实际发出澄清即计一次，作答或执行失败仍计",
            "detection_space": "固定模板的 time_range 与 customer，无模型歧义检测",
            "upper_bound_rule": "0/N 时 95% rule of three，封顶 100%，非零事件不适用",
        },
    }


def summarize_pair(plan: Plan, arms: dict[Arm, list[Item]], *, mode: Mode) -> dict[str, Any]:
    expected = [case.id for case in plan.cases]
    if any([item.id for item in arms[arm]] != expected for arm in ("off", "on")):
        raise ValueError("双臂须完整配对，并保持冻结题号顺序")
    for items in arms.values():
        for item in items:
            if item.ex and (item.terminal != "completed" or item.final_candidate_ref is None):
                raise ValueError("EX 通过须有执行终态和候选引用")
    off, on = arms["off"], arms["on"]

    def group(indices: list[int]) -> dict[str, Any]:
        cases = [plan.cases[i] for i in indices]
        baseline = [off[i] for i in indices]
        treatment = [on[i] for i in indices]
        return {
            "off": _metrics(cases, baseline),
            "on": _metrics(cases, treatment),
            "paired_observed_turn_delta_mean": round(
                sum(on[i].clarification_turns - off[i].clarification_turns for i in indices) / len(indices), 4,
            ),
            "paired_scored_turn_delta_mean": round(
                sum(on[i].scored_turns - off[i].scored_turns for i in indices) / len(indices), 4,
            ),
            "wrong_to_right": [expected[i] for i in indices if not off[i].ex and on[i].ex],
            "right_to_wrong": [expected[i] for i in indices if off[i].ex and not on[i].ex],
            "on_memory": {
                "hits": sum(item.memory is not None and item.memory.hit is True for item in treatment),
                "adopted": sum(item.memory is not None and item.memory.status == "adopted" for item in treatment),
                "status": dict(Counter(item.memory.status if item.memory else "unavailable" for item in treatment)),
            },
        }

    layers = {layer: group([i for i, c in enumerate(plan.cases) if c.layer == layer]) for layer in LAYERS}
    total = group(list(range(len(expected))))
    pair_rows = []
    expected_outcomes = []
    for case, control, candidate in zip(plan.cases, off, on, strict=True):
        expected_visible = case.preference is not None and not case.delete and case.owner == case.reader
        correct = (
            all(item.new_session and item.terminal == "completed" and item.ex
                and item.confirmed == (case.preference is not None) and item.deleted == case.delete
                and item.preference_visible == expected_visible for item in (control, candidate))
            and control.final_candidate_ref == case.candidate_off
            and candidate.final_candidate_ref == case.candidate_on
            and control.memory is not None and control.memory.status == "skipped" and control.memory.hit is None
            and candidate.memory is not None and candidate.memory.status == case.status_on
            and control.clarification_turns == int(case.answer is not None)
            and candidate.clarification_turns == int(case.answer is not None and case.status_on != "adopted")
        )
        expected_outcomes.append(correct)
        pair_rows.append({
            "id": case.id, "layer": case.layer, "expected_preference_visible": expected_visible,
            "off": control.model_dump(), "on": candidate.model_dump(), "expected_behavior": correct,
            "observed_turn_delta": candidate.clarification_turns - control.clarification_turns,
            "scored_turn_delta": candidate.scored_turns - control.scored_turns,
        })
    off_false, on_false = (total[arm]["false_clarify"] for arm in ("off", "on"))
    gates = {
        "reusable_turns_decrease": layers["reusable"]["paired_scored_turn_delta_mean"] < 0,
        "false_clarify_not_higher": off_false["clear_total"] > 0
        and Fraction(on_false["count"], on_false["clear_total"]) <= Fraction(off_false["count"], off_false["clear_total"]),
        "final_ex_not_lower": total["on"]["ex"] >= total["off"]["ex"],
        "reduced_cases_have_correct_terminal": all(
            row["expected_behavior"] for row in pair_rows if row["scored_turn_delta"] < 0
        ),
        "frozen_scenarios_pass": all(expected_outcomes),
    }
    return {
        "stage": STAGE, "mode": mode, "total": total, "layers": layers, "gates": gates,
        "accepted": mode == "postgresql" and all(gates.values()), "pairs": pair_rows,
    }


def run_metadata(plan: Plan, arm: Arm, mode: Mode) -> dict[str, Any]:
    configuration = {
        "dataset": {"split": "dev", "sha256": PLAN_SHA256, "sample_count": len(plan.cases)},
        "data_snapshot": {"version": plan.version, "orders": len(plan.orders)},
        "engine": "D22 fixed SQL templates", "model": {"name": None, "seed": 42, "temperature": 0.0, "enable_thinking": False},
        "rag": {"enabled": False}, "planning": {"enabled": False},
        "sandbox": {"max_rows": SANDBOX_MAX_ROWS, "statement_timeout_ms": SANDBOX_TIMEOUT_MS},
    }
    return {
        "stage": STAGE, "mode": mode, "arm": arm, **configuration,
        "pair_id": sha256_text(json.dumps(configuration, sort_keys=True)),
        "memory": memory_run_config(enabled=arm == "on", snapshot_version=plan.version),
    }


def write_pair(path: Path, plan: Plan, arms: dict[Arm, list[Item]], *, mode: Mode) -> dict[str, Any]:
    report = summarize_pair(plan, arms, mode=mode)
    path.mkdir(parents=True, exist_ok=False)
    for arm in ("off", "on"):
        directory = path / arm
        directory.mkdir()
        (directory / "run.json").write_text(json.dumps(run_metadata(plan, arm, mode), indent=2) + "\n", encoding="utf-8")
        (directory / "items.jsonl").write_text(
            "".join(item.model_dump_json() + "\n" for item in arms[arm]), encoding="utf-8",
        )
    (path / "pair.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def _strict_json(source: str) -> dict[str, Any]:
    def object_with_unique_keys(pairs: list[tuple[str, object]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("配对产物包含重复字段")
        return result

    parsed = json.loads(source, object_pairs_hook=object_with_unique_keys)
    if not isinstance(parsed, dict):
        raise ValueError("配对产物须为 JSON 对象")
    return parsed


def verify_pair(path: Path) -> dict[str, Any]:
    plan = load_plan()
    stored = _strict_json((path / "pair.json").read_text(encoding="utf-8"))
    mode = stored.get("mode")
    if mode not in ("postgresql", "test_double"):
        raise ValueError("无法识别配对执行环境")
    if {entry.name for entry in path.iterdir()} != {"off", "on", "pair.json"}:
        raise ValueError("配对目录包含非协议文件")
    arms = {}
    for arm in ("off", "on"):
        directory = path / arm
        if {entry.name for entry in directory.iterdir()} != {"run.json", "items.jsonl"}:
            raise ValueError("单臂目录包含非协议文件")
        metadata = _strict_json((directory / "run.json").read_text(encoding="utf-8"))
        if json.dumps(metadata, sort_keys=True) != json.dumps(run_metadata(plan, arm, mode), sort_keys=True):
            raise ValueError("运行元信息与冻结规格不一致")
        arms[arm] = [Item.model_validate(_strict_json(line)) for line in (directory / "items.jsonl").read_text(encoding="utf-8").splitlines()]
    report = summarize_pair(plan, arms, mode=mode)
    if json.dumps(report, sort_keys=True) != json.dumps(stored, sort_keys=True):
        raise ValueError("配对报告与逐题产物不一致")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    try:
        report = verify_pair(args.run_dir)
    except (OSError, ValueError, TypeError):
        parser.exit(1, "Memory 配对产物验证失败\n")
    print(f"已复核 {len(report['pairs'])} 对，环境 {report['mode']}，验收通过 {report['accepted']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
