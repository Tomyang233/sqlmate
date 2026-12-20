"""把评测集按 split 拆成可公开的 dev.json 与私有的 test.json。

公开仓库只保留 dev 样本；test 样本导出到仓库外，不进入版本控制。
两边都输出「按 id 排序后的规范化内容 sha256」，用于和历史整文件 hash 对齐：
dev 子集内容不变时，该值稳定，不随文件格式与条目顺序变化。

用法：
    uv run python scripts/export_public_dataset.py \
        --source data/eval/gold.json \
        --dev data/eval/dev.json \
        --test /home/yyy/apps/sqlmate-private/test.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any


def content_sha256(items: list[dict[str, Any]]) -> str:
    """按 id 排序后的规范化 JSON 哈希，与文件排版、条目顺序无关。"""
    ordered = sorted(items, key=lambda item: str(item.get("id", "")))
    payload = json.dumps(
        ordered,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def split_items(items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    dev = [item for item in items if item.get("split") == "dev"]
    test = [item for item in items if item.get("split") == "test"]
    others = [item for item in items if item.get("split") not in {"dev", "test"}]
    if others:
        raise ValueError(f"存在既非 dev 也非 test 的样本：{[i.get('id') for i in others][:5]}")
    return dev, test


def write_json(path: Path, items: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(items, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="按 split 导出公开 dev 与私有 test 数据集")
    parser.add_argument("--source", type=Path, default=Path("data/eval/gold.json"))
    parser.add_argument("--dev", type=Path, default=Path("data/eval/dev.json"))
    parser.add_argument("--test", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true", help="只打印统计，不写文件")
    args = parser.parse_args()

    raw = args.source.read_text(encoding="utf-8")
    items = json.loads(raw)
    dev, test = split_items(items)

    print(f"source: {args.source}  sha256={hashlib.sha256(raw.encode('utf-8')).hexdigest()}")
    print(f"total={len(items)}  dev={len(dev)}  test={len(test)}")
    print(f"dev_content_sha256={content_sha256(dev)}")
    print(f"test_content_sha256={content_sha256(test)}")

    if args.dry_run:
        return

    write_json(args.dev, dev)
    write_json(args.test, test)
    print(f"written: {args.dev}")
    print(f"written: {args.test}")


if __name__ == "__main__":
    main()
