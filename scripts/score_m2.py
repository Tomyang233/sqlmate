"""M2 计分与 G4 验收。

先冻结目标集，再跑 dev 140，最后评分：

    uv run python -m scripts.score_m2 freeze \
      --dataset data/eval/gold.json --output artifacts/m2/targets_dev.json
    uv run python -m scripts.score_m2 score \
      --dataset data/eval/gold.json --targets artifacts/m2/targets_dev.json \
      --baseline-dir artifacts/runs/<A1.1> --run-dir artifacts/runs/<M2>

目标集只由 dev gold 的歧义槽位决定，不读取任何运行结果。评分会重新推导目标集并
校验数据集哈希，防止运行后调整分母。test 样本不参与。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from sqlmate.agent.clarify.protocol import (
    CLARIFICATION_SLOTS,
    clarification_protocol_hash,
)
from sqlmate.evaluation.artifacts import sha256_file
from sqlmate.evaluation.clarify.user_simulator import OUTCOME_MATCHED
from sqlmate.evaluation.dataset.dataset import EvalSample, load_samples

M2_DEV_TARGET_COUNT = 22
M2_DEV_CLEAR_COUNT = 83
M2_DEV_TOTAL = 140
M2_BASELINE_AMBIGUOUS_EX = 23
M2_BASELINE_TOTAL_EX = 119


def _dev_samples(dataset_path: Path) -> list[EvalSample]:
    samples = [sample for sample in load_samples(dataset_path) if sample.split == "dev"]
    if any(sample.split == "test" for sample in samples):
        raise ValueError("M2 验收不得使用 test 样本")
    return samples


def target_ids(samples: list[EvalSample]) -> list[str]:
    """冻结口径：dev Ambiguous 且 gold 槽位属于 M2 v1 六槽位。"""
    return sorted(
        sample.id
        for sample in samples
        if sample.category == "ambiguous"
        and sample.ambiguity is not None
        and sample.ambiguity.slot in CLARIFICATION_SLOTS
    )


def build_manifest(
    samples: list[EvalSample], *, dataset_sha256: str | None = None
) -> dict[str, Any]:
    ids = target_ids(samples)
    return {
        "version": 1,
        "split": "dev",
        "category": "ambiguous",
        "protocol_version": "v1",
        "protocol_hash": clarification_protocol_hash(),
        "slots": list(CLARIFICATION_SLOTS),
        "dataset_sha256": dataset_sha256,
        "target_count": len(ids),
        "target_ids": ids,
    }


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path} 必须是 JSON 对象")
    return value


def _read_records(path: Path) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        sample_id = record["sample"]["id"]
        if sample_id in records:
            raise ValueError(f"{path} 存在重复样本 {sample_id}")
        records[sample_id] = record
    return records


def _clarify(record: dict[str, Any]) -> dict[str, Any]:
    value = record.get("clarify")
    return value if isinstance(value, dict) else {}


def _triggered(record: dict[str, Any]) -> bool:
    clarify = _clarify(record)
    detection = clarify.get("detection")
    divergent = isinstance(detection, dict) and bool(detection.get("divergent"))
    # divergent 覆盖「问了但作答/重生成失败、没有第二轮」的情况；asked_slot
    # 覆盖实际进入第二轮的情况，二者任一都按误追问计，避免低估。
    return divergent or clarify.get("asked_slot") is not None


def _target_trace(record: dict[str, Any], gold_slot: str) -> dict[str, Any]:
    clarify = _clarify(record)
    detection = clarify.get("detection")
    detected = isinstance(detection, dict) and bool(detection.get("divergent"))
    asked_slot = clarify.get("asked_slot")
    correct_slot = asked_slot == gold_slot
    matched = clarify.get("oracle_outcome") == OUTCOME_MATCHED
    final_ex = bool((record.get("final") or {}).get("ex"))
    final_turn = clarify.get("final_turn")
    success = (
        detected
        and correct_slot
        and matched
        and final_ex
        and final_turn == 2
    )
    return {
        "id": record["sample"]["id"],
        "gold_slot": gold_slot,
        "detected": detected,
        "asked_slot": asked_slot,
        "correct_slot": correct_slot,
        "oracle_outcome": clarify.get("oracle_outcome"),
        "matched": matched,
        "final_turn": final_turn,
        "final_ex": final_ex,
        "terminated_reason": clarify.get("terminated_reason"),
        "success": success,
    }


def _turn_violations(records: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    for sample_id, record in records.items():
        clarify = _clarify(record)
        max_turns = clarify.get("max_turns")
        attempts = record.get("attempts") or []
        final_turn = clarify.get("final_turn")
        reason: str | None = None
        if not isinstance(max_turns, int) or max_turns < 1:
            reason = "missing_max_turns"
        elif len(attempts) > max_turns:
            reason = "too_many_turns"
        elif not isinstance(final_turn, int) or not 1 <= final_turn <= len(attempts):
            reason = "invalid_final_turn"
        if reason is not None:
            violations.append({"id": sample_id, "reason": reason})
    return violations


def score_samples(
    samples: list[EvalSample],
    records: dict[str, dict[str, Any]],
    baseline_records: dict[str, dict[str, Any]],
    manifest: dict[str, Any],
) -> dict[str, Any]:
    """对已冻结目标集评分；输入必须都是 dev 全量记录。"""
    expected_ids = {sample.id for sample in samples}
    if set(records) != expected_ids or set(baseline_records) != expected_ids:
        raise ValueError("候选与基线必须包含同一套 dev 全量样本")

    current_manifest = build_manifest(samples)
    for key in ("protocol_hash", "target_count", "target_ids"):
        if manifest.get(key) != current_manifest[key]:
            raise ValueError(f"目标清单与当前数据/协议不一致：{key}")
    if manifest.get("split") != "dev":
        raise ValueError("M2 验收只允许 dev")

    gold_slots = {
        sample.id: sample.ambiguity.slot
        for sample in samples
        if sample.ambiguity is not None
    }
    traces = [
        _target_trace(records[sample_id], gold_slots[sample_id])
        for sample_id in manifest["target_ids"]
    ]
    target_total = len(traces)
    if target_total == 0:
        raise ValueError("目标集为空，拒绝评分")

    clear_ids = sorted(
        sample.id for sample in samples if sample.category == "clear"
    )
    false_clarify_ids = [
        sample_id for sample_id in clear_ids if _triggered(records[sample_id])
    ]

    def ex(record: dict[str, Any]) -> bool:
        return bool((record.get("final") or {}).get("ex"))

    ambiguous_ids = sorted(
        sample.id for sample in samples if sample.category == "ambiguous"
    )
    fixed_ids = sorted(
        sample_id
        for sample_id in expected_ids
        if not ex(baseline_records[sample_id]) and ex(records[sample_id])
    )
    regressed_ids = sorted(
        sample_id
        for sample_id in expected_ids
        if ex(baseline_records[sample_id]) and not ex(records[sample_id])
    )
    success_ids = {trace["id"] for trace in traces if trace["success"]}
    unattributed_fixed_ids = [
        sample_id
        for sample_id in fixed_ids
        if sample_id in ambiguous_ids and sample_id not in success_ids
    ]

    total_ex = sum(1 for record in records.values() if ex(record))
    baseline_total_ex = sum(1 for record in baseline_records.values() if ex(record))
    ambiguous_ex = sum(1 for sample_id in ambiguous_ids if ex(records[sample_id]))
    baseline_ambiguous_ex = sum(
        1 for sample_id in ambiguous_ids if ex(baseline_records[sample_id])
    )
    turn_violations = _turn_violations(records)

    gates = {
        "ambiguous_ex_above_baseline": ambiguous_ex > baseline_ambiguous_ex,
        "improvements_attributed_to_clarification": not unattributed_fixed_ids,
        "clear_false_clarify_zero": not false_clarify_ids,
        "total_ex_not_below_baseline": total_ex >= baseline_total_ex,
        "turns_bounded": not turn_violations,
        "no_test_samples": all(sample.split == "dev" for sample in samples),
    }
    denominator = {
        "target_total": target_total,
        "clear_total": len(clear_ids),
        "dev_total": len(samples),
        "ambiguous_total": len(ambiguous_ids),
    }
    return {
        "version": 1,
        "g4_pass": all(gates.values()),
        "gates": gates,
        "denominators": denominator,
        "target": {
            "detected": sum(1 for trace in traces if trace["detected"]),
            "correct_slot": sum(1 for trace in traces if trace["correct_slot"]),
            "matched": sum(1 for trace in traces if trace["matched"]),
            "final_ex": sum(1 for trace in traces if trace["final_ex"]),
            "success": len(success_ids),
            "success_rate": round(len(success_ids) / target_total, 4),
            "traces": traces,
        },
        "ex": {
            "total": total_ex,
            "baseline_total": baseline_total_ex,
            "ambiguous": ambiguous_ex,
            "baseline_ambiguous": baseline_ambiguous_ex,
        },
        "clear_false_clarify": {
            "count": len(false_clarify_ids),
            "rate": round(len(false_clarify_ids) / len(clear_ids), 4)
            if clear_ids
            else 0.0,
            "ids": false_clarify_ids,
        },
        "paired": {
            "fixed_ids": fixed_ids,
            "regressed_ids": regressed_ids,
            "net": len(fixed_ids) - len(regressed_ids),
            "unattributed_ambiguous_fixed_ids": unattributed_fixed_ids,
        },
        "turn_violations": turn_violations,
    }


def render_markdown(score: dict[str, Any]) -> str:
    target = score["target"]
    ex = score["ex"]
    clear = score["clear_false_clarify"]
    paired = score["paired"]
    lines = [
        "# M2 · G4 验收",
        "",
        f"**总判定：{'通过' if score['g4_pass'] else '未通过'}**",
        "",
        "| 指标 | 结果 |",
        "| --- | ---: |",
        f"| dev EX@final | {ex['total']} / {score['denominators']['dev_total']}"
        f"（基线 {ex['baseline_total']}） |",
        f"| Ambiguous EX@final | {ex['ambiguous']} / {score['denominators']['ambiguous_total']}"
        f"（基线 {ex['baseline_ambiguous']}） |",
        f"| 应澄清集合：检测 / 问对槽位 / matched / 最终 EX | "
        f"{target['detected']} / {target['correct_slot']} / {target['matched']} / "
        f"{target['final_ex']}（分母 {score['denominators']['target_total']}） |",
        f"| 澄清成功率 | {target['success']} / {score['denominators']['target_total']}"
        f"（{target['success_rate'] * 100:.2f}%） |",
        f"| Clear 误追问 | {clear['count']} / {score['denominators']['clear_total']}"
        f"（{clear['rate'] * 100:.2f}%） |",
        f"| 失败 → 正确 / 正确 → 失败 / 净增 | "
        f"{len(paired['fixed_ids'])} / {len(paired['regressed_ids'])} / {paired['net']:+d} |",
        "",
        "## 验收门",
        "",
        "| 检查 | 结果 |",
        "| --- | --- |",
    ]
    lines.extend(
        f"| {name} | {'通过' if passed else '未通过'} |"
        for name, passed in score["gates"].items()
    )
    lines.extend(
        [
            "",
            "## 逐题转移与归因",
            "",
            f"- 失败 → 正确：{', '.join(paired['fixed_ids']) or '无'}",
            f"- 正确 → 失败：{', '.join(paired['regressed_ids']) or '无'}",
            "- 未能归因到槽位澄清的 Ambiguous 增益："
            f"{', '.join(paired['unattributed_ambiguous_fixed_ids']) or '无'}",
            f"- 轮次违规：{json.dumps(score['turn_violations'], ensure_ascii=False) or '无'}",
            "",
            "## 应澄清集合逐题链路",
            "",
            "| 样本 | gold 槽位 | 检测 | 追问槽位 | outcome | 终态轮 | EX | 成功 |",
            "| --- | --- | --- | --- | --- | ---: | --- | --- |",
        ]
    )
    for trace in target["traces"]:
        lines.append(
            f"| {trace['id']} | {trace['gold_slot']} | "
            f"{'是' if trace['detected'] else '否'} | {trace['asked_slot'] or '—'} | "
            f"{trace['oracle_outcome'] or '—'} | {trace['final_turn']} | "
            f"{'是' if trace['final_ex'] else '否'} | {'是' if trace['success'] else '否'} |"
        )
    observation = score.get("observability")
    cost = score.get("cost") or {}
    if observation:
        lines.extend(
            [
                "",
                "## 观测与成本",
                "",
                f"- EX@first / EX@final：{observation.get('ex_first')} / "
                f"{observation.get('ex_final')}",
                f"- 平均轮数（全体 / 实际追问）：{cost.get('avg_turns_all')} / "
                f"{cost.get('avg_turns_asked')}",
                f"- 终止原因：{json.dumps(cost.get('terminated_reasons') or {}, ensure_ascii=False)}",
                f"- tokens 拆分：{json.dumps(cost.get('tokens') or {}, ensure_ascii=False)}",
                f"- 延迟拆分（秒）：{json.dumps(cost.get('latency_s') or {}, ensure_ascii=False)}",
            ]
        )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    freeze = subparsers.add_parser("freeze", help="运行前冻结 dev 22 条应澄清集合")
    freeze.add_argument("--dataset", type=Path, required=True)
    freeze.add_argument("--output", type=Path, required=True)

    score_parser = subparsers.add_parser("score", help="计算 M2 指标并判定 G4")
    score_parser.add_argument("--dataset", type=Path, required=True)
    score_parser.add_argument("--targets", type=Path, required=True)
    score_parser.add_argument("--baseline-dir", type=Path, required=True)
    score_parser.add_argument("--run-dir", type=Path, required=True)

    args = parser.parse_args(argv)
    samples = _dev_samples(args.dataset)

    if args.command == "freeze":
        if len(samples) != M2_DEV_TOTAL:
            raise ValueError(f"dev 必须为 {M2_DEV_TOTAL} 条，实际 {len(samples)}")
        manifest = build_manifest(samples, dataset_sha256=sha256_file(args.dataset))
        if manifest["target_count"] != M2_DEV_TARGET_COUNT:
            raise ValueError(
                f"应澄清集合必须为 {M2_DEV_TARGET_COUNT} 条，实际 {manifest['target_count']}"
            )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return 0

    manifest = _read_json(args.targets)
    run = _read_json(args.run_dir / "run.json")
    baseline_run = _read_json(args.baseline_dir / "run.json")
    records = _read_records(args.run_dir / "items.jsonl")
    baseline_records = _read_records(args.baseline_dir / "items.jsonl")
    expected_dataset_hash = sha256_file(args.dataset)
    if manifest.get("dataset_sha256") != expected_dataset_hash:
        raise ValueError("目标清单的数据集哈希与当前 gold.json 不一致")
    for label, metadata in (("候选", run), ("基线", baseline_run)):
        dataset = metadata.get("dataset") or {}
        if dataset.get("split") != "dev" or dataset.get("sample_count") != M2_DEV_TOTAL:
            raise ValueError(f"{label}必须是 dev {M2_DEV_TOTAL} 正式运行")
        if dataset.get("fast_slice") is not None:
            raise ValueError(f"{label}不能是 fast 切片")
        if dataset.get("sha256") != expected_dataset_hash:
            raise ValueError(f"{label}数据集哈希与当前 dev 不一致")

    result = score_samples(samples, records, baseline_records, manifest)
    if result["denominators"] != {
        "target_total": M2_DEV_TARGET_COUNT,
        "clear_total": M2_DEV_CLEAR_COUNT,
        "dev_total": M2_DEV_TOTAL,
        "ambiguous_total": 35,
    }:
        raise ValueError(f"dev 分层分母不符合 G4 冻结口径：{result['denominators']}")
    if result["ex"]["baseline_ambiguous"] != M2_BASELINE_AMBIGUOUS_EX:
        raise ValueError("基线 Ambiguous EX 不是 A1.1 冻结值 23/35")
    if result["ex"]["baseline_total"] != M2_BASELINE_TOTAL_EX:
        raise ValueError("基线 dev EX 不是 A1.1 冻结值 119/140")

    summary = _read_json(args.run_dir / "summary.json")
    baseline_summary = _read_json(args.baseline_dir / "summary.json")
    result["gates"]["no_gold_errors"] = (
        summary.get("gold_errors") == 0 and baseline_summary.get("gold_errors") == 0
    )
    result["g4_pass"] = all(result["gates"].values())
    result["observability"] = {
        "ex_first": summary.get("ex_first"),
        "ex_first_rate": summary.get("ex_first_rate"),
        "ex_final": summary.get("ex_final"),
        "ex_final_rate": summary.get("ex_final_rate"),
        "transitions": summary.get("transitions"),
    }
    result["cost"] = summary.get("clarify") or {"enabled": False}
    (args.run_dir / "acceptance.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (args.run_dir / "acceptance.md").write_text(
        render_markdown(result), encoding="utf-8"
    )
    print(render_markdown(result))
    return 0 if result["g4_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
