#!/usr/bin/env python3
"""把证据页数据导出为静态快照，供 Cloudflare Pages / GitHub Pages 只读托管。

用法：
    uv run python scripts/export_evidence.py
    uv run python scripts/export_evidence.py --run-id <run_id> --baseline-run-id <run_id>
    uv run python scripts/export_evidence.py --out /tmp/evidence

产物（默认写入 ``../sqlmate_frontend/public/evidence/``，Vite 构建时原样拷入 dist）：
    index.json                          run 列表、每个 run 预配的基线、generated_at
    runs/<run_id>.json                  不对比的完整证据
    runs/<run_id>__vs__<baseline>.json  预配对比较的证据

口径与页面一致：只导出 dev 完整 run，不调模型、不重跑沙箱；导出物不得包含
test 样本与 ``candidate_sqls``。快照是构建产物，不入库，新 run 落地后需重新导出。
"""

from __future__ import annotations

import sys
from pathlib import Path

# 脚本直跑时 sys.path[0] 是 scripts/，需把项目根加入才能 import sqlmate
# （与仓库内其他脚本一致，无需额外设置 PYTHONPATH）。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import json
from datetime import datetime
from typing import Any, Sequence

from sqlmate.settings import get_settings
from sqlmate.web.evidence import EvidenceError, build_evidence, list_runs

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = PROJECT_ROOT.parent / "sqlmate_frontend" / "public" / "evidence"
FORBIDDEN_KEY = "candidate_sqls"


def pick_baseline(runs: Sequence[dict[str, Any]], selected_id: str) -> str | None:
    """按前端 ``pickBaseline`` 的同一规则预配对比基线。"""
    selected = next((run for run in runs if run["run_id"] == selected_id), None)
    others = [run for run in runs if run["run_id"] != selected_id]
    if selected is None:
        return str(others[0]["run_id"]) if others else None
    comparable = [
        run
        for run in others
        if run.get("dataset_sha256") == selected.get("dataset_sha256")
        and run.get("model") == selected.get("model")
        and run.get("seed") == selected.get("seed")
        and run.get("temperature") == selected.get("temperature")
    ]
    preferred = next((run for run in comparable if run.get("stage") == "m2"), None)
    if preferred is not None:
        return str(preferred["run_id"])
    return str(comparable[0]["run_id"]) if comparable else None


def export_evidence(
    *,
    out: Path,
    root: Path | None = None,
    run_ids: Sequence[str] | None = None,
    baseline_run_id: str | None = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """导出指定 run（默认全部）为静态快照，返回 index 摘要与写入文件列表。"""
    runs = list_runs(root)
    if not runs:
        raise EvidenceError("artifacts/runs/ 下没有可展示的 dev 完整 run")

    if run_ids:
        known = {str(run["run_id"]) for run in runs}
        missing = [run_id for run_id in run_ids if run_id not in known]
        if missing:
            raise EvidenceError(
                "不是可展示的 dev 完整 run: " + ", ".join(missing)
            )
        selected = [run for run in runs if run["run_id"] in set(run_ids)]
    else:
        selected = list(runs)

    timestamp = generated_at or datetime.now().astimezone().isoformat(timespec="seconds")
    runs_dir = out / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    # 快照目录整体重写：清掉上一版遗留的 run 文件，避免列表里看不到的旧数据被误读。
    for stale in runs_dir.glob("*.json"):
        stale.unlink()

    index_runs: list[dict[str, Any]] = []
    written: list[Path] = []
    for run in selected:
        run_id = str(run["run_id"])
        baseline = baseline_run_id or pick_baseline(runs, run_id)
        if baseline == run_id:
            baseline = None
        entry = dict(run)
        entry["baseline_run_id"] = baseline
        index_runs.append(entry)

        plain = build_evidence(run_id, None, root=root)
        _assert_exportable(plain, run_id)
        written.append(_write_json(runs_dir / f"{run_id}.json", plain))

        if baseline:
            compared = build_evidence(run_id, baseline, root=root)
            _assert_exportable(compared, run_id)
            written.append(
                _write_json(runs_dir / f"{run_id}__vs__{baseline}.json", compared)
            )

    index = {
        "generated_at": timestamp,
        "source": {
            "artifacts_dir": str(root or get_settings().artifacts_dir),
            "run_count": len(index_runs),
        },
        "runs": index_runs,
    }
    written.insert(0, _write_json(out / "index.json", index))
    return {"generated_at": timestamp, "runs": index_runs, "files": written}


def _write_json(path: Path, payload: dict[str, Any]) -> Path:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return path


def _assert_exportable(payload: dict[str, Any], run_id: str) -> None:
    """发布前闸门：只允许 dev 证据，且不得夹带 candidate_sqls。"""
    run = payload.get("run") or {}
    if run.get("split") != "dev":
        raise EvidenceError(f"{run_id} 不是 dev 运行，禁止导出")
    if _contains_key(payload, FORBIDDEN_KEY):
        raise EvidenceError(f"{run_id} 的导出物包含 {FORBIDDEN_KEY}，禁止发布")


def _contains_key(value: Any, key: str) -> bool:
    if isinstance(value, dict):
        return any(
            str(item_key) == key or _contains_key(item_value, key)
            for item_key, item_value in value.items()
        )
    if isinstance(value, list):
        return any(_contains_key(item, key) for item in value)
    return False


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导出证据页静态快照")
    parser.add_argument("--artifacts-dir", type=Path, default=None, help="artifacts/runs 目录")
    parser.add_argument("--out", type=Path, default=None, help="导出目录")
    parser.add_argument(
        "--run-id",
        dest="run_ids",
        action="append",
        default=None,
        help="只导出指定 run，可重复",
    )
    parser.add_argument("--baseline-run-id", default=None, help="统一指定对比基线")
    args = parser.parse_args(argv)

    out = args.out or DEFAULT_OUT
    if args.out is None and not DEFAULT_OUT.parents[1].is_dir():
        parser.error(f"找不到前端目录 {DEFAULT_OUT.parents[1]}，请用 --out 指定导出目录")

    result = export_evidence(
        out=out,
        root=args.artifacts_dir,
        run_ids=args.run_ids,
        baseline_run_id=args.baseline_run_id,
    )
    print(f"已导出 {len(result['runs'])} 个 run 到 {out}")
    print(f"generated_at = {result['generated_at']}")
    for path in result["files"]:
        print(f"  {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
