"""从合成快照复现 D22 的偏好决策，生成并复核可共享的离线轨迹。"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from sqlmate.agent.memory_trace import memory_run_config
from sqlmate.web.demo.demo_identity import DemoCustomerBinding
from sqlmate.web.demo.demo_reports import find_request
from sqlmate.web.demo.memory_preferences import QueryPreferences

SNAPSHOT_VERSION = 1
_DEFAULT = "本人订单（可用默认时间范围）"
_REQUIRED = "本人订单"
_SYNTHETIC_BINDING = DemoCustomerBinding(
    account="synthetic-a", customer_unique_id="0" * 32, binding_version=1, enabled=True,
)


@dataclass(frozen=True)
class SnapshotCase:
    question: str
    saved_time_range: str | None
    reply: str | None = None
    read_error: bool = False
    eligible: bool = True


_CASES = (
    SnapshotCase(_DEFAULT, "rolling_30d", "all"),
    SnapshotCase(_REQUIRED, "rolling_30d", "all"),
    SnapshotCase(_DEFAULT, None, "all"),
    SnapshotCase(_DEFAULT, "rolling_30d", "all", read_error=True),
    SnapshotCase(_DEFAULT, "legacy", "all"),
    SnapshotCase(_DEFAULT, "calendar_month", "all"),
    SnapshotCase("本人订单（全部订单）", "rolling_30d"),
    SnapshotCase(_REQUIRED, "rolling_30d", "rolling_30d"),
    SnapshotCase("近一月热销商品", "rolling_30d", eligible=False),
    SnapshotCase(_REQUIRED, "rolling_30d"),
)


def _case_record(case: SnapshotCase, index: int, enabled: bool) -> dict[str, Any]:
    request = find_request(case.question)
    if request is None:
        raise ValueError("合成快照引用了未知查询模板")
    preferences = QueryPreferences({})
    if request.uses_preferences(enabled=enabled, eligible=case.eligible):
        values = {} if case.saved_time_range is None else {"time_range": case.saved_time_range}
        preferences = (
            QueryPreferences({}, failure="read_error")
            if case.read_error else QueryPreferences.from_values(values, _SYNTHETIC_BINDING)
        )

    answer, pending, decision = request.resolve(preferences, enabled=enabled, eligible=case.eligible)
    report = request.report
    if pending is None:
        final_ref = report.candidate_ref(answer)
    elif case.reply is None:
        final_ref = None
    else:
        final_ref = report.candidate_ref(case.reply)
        suggested_ref = report.candidate_ref(pending.options[0]["id"]) if decision.status == "ranked" else None
        decision = decision.after_clarification(suggested_ref, final_ref)

    return {
        "index": index,
        "memory": asdict(decision),
        "clarification_turns": int(pending is not None),
        "terminal": "candidate_selected" if final_ref is not None else "pending_clarification",
        "final_candidate_ref": final_ref,
    }


def replay(enabled: bool) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    meta = {
        "kind": "memory-decision-replay",
        "memory": memory_run_config(enabled=enabled, snapshot_version=SNAPSHOT_VERSION),
        "sample_count": len(_CASES),
    }
    return meta, [_case_record(case, index, enabled) for index, case in enumerate(_CASES, start=1)]


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("轨迹包含重复字段")
    return fields


def _canonical(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def write_replay(run_dir: Path, *, enabled: bool) -> None:
    meta, items = replay(enabled)
    run_dir.mkdir(parents=True, exist_ok=False)
    (run_dir / "run.json").write_text(_canonical(meta) + "\n", encoding="utf-8")
    (run_dir / "items.jsonl").write_text("".join(_canonical(item) + "\n" for item in items), encoding="utf-8")


def verify_replay(run_dir: Path) -> int:
    """按白名单复算整份轨迹，拒绝其他文件、额外字段、非预期值及缺题。"""
    if {path.name for path in run_dir.iterdir()} != {"run.json", "items.jsonl"}:
        raise ValueError("轨迹目录应只包含 run.json 和 items.jsonl")
    meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
    items = [
        json.loads(line, object_pairs_hook=_unique_fields)
        for line in (run_dir / "items.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    if not isinstance(meta, dict) or not isinstance(meta.get("memory"), dict):
        raise ValueError("缺少 Memory 运行字段")
    enabled = meta["memory"].get("enabled")
    if type(enabled) is not bool:
        raise ValueError("Memory 开关必须为布尔值")
    expected_meta, expected_items = replay(enabled)
    if _canonical(meta) != _canonical(expected_meta):
        raise ValueError("运行字段与合成快照不一致")
    if _canonical(items) != _canonical(expected_items):
        raise ValueError("逐题字段与合成快照不一致")
    return len(items)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--memory", choices=("on", "off"))
    mode.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    try:
        if not args.verify:
            write_replay(args.run_dir, enabled=args.memory == "on")
        count = verify_replay(args.run_dir)
    except (OSError, ValueError) as exc:
        # 避免把不可信轨迹的字段与内容回显到终端。
        parser.exit(1, f"Memory 轨迹生成或复核失败（{type(exc).__name__}）\n")
    print(f"通过 Memory 轨迹复核，共 {count} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
