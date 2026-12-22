"""从已落盘的 attempts 回放查询规划。无需模型或数据库。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Iterator

from .records import item_from_record


def replay_item(record: dict[str, Any]) -> dict[str, Any]:
    item = item_from_record(record)
    return {
        "sample_id": item.id,
        "final_turn": item.final_turn,
        "final_sql": item.predicted_sql,
        "final_execution_ok": item.execution_ok,
        "final_ex": item.ex,
        "turns": [
            {
                "attempt": attempt.get("attempt", position),
                "selected": position == item.final_turn,
                "sql": attempt.get("sql", ""),
                "planning": attempt.get("planning"),
            }
            for position, attempt in enumerate(item.attempts, start=1)
        ],
    }


def replay_run(run_dir: Path, sample_id: str | None = None) -> Iterator[dict[str, Any]]:
    metadata = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    planning = metadata.get("planning", {"enabled": False})
    if sample_id is None:
        yield {"run_id": metadata.get("run_id"), "planning": planning}
    with (run_dir / "items.jsonl").open(encoding="utf-8") as items:
        for line in items:
            if not line.strip():
                continue
            record = json.loads(line)
            if sample_id is None or (record.get("sample") or {}).get("id") == sample_id:
                replay = replay_item(record)
                if sample_id is not None:
                    replay["planning"] = planning
                yield replay


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="离线回放运行目录中的规划轨迹")
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--sample-id")
    args = parser.parse_args(argv)
    found = False
    for record in replay_run(args.run_dir, args.sample_id):
        print(json.dumps(record, ensure_ascii=False))
        found = True
    if not found:
        parser.error("运行目录中没有该样本")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
