"""文档拆分命令：默认预览，显式应用计划，独立校验应用结果。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .document_split import (
    apply_plan,
    build_plan,
    read_text,
    repository_path,
    show_diff,
    verify_plan,
)

ROOT = Path(__file__).resolve().parents[2]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", nargs="?")
    parser.add_argument("--root", type=Path, default=ROOT, help="仓库根目录，默认自动定位")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--apply", metavar="PLAN", help="应用已审阅的计划")
    modes.add_argument("--verify", metavar="PLAN", help="校验文件、链接与拆分记录")
    modes.add_argument("--plan", metavar="PLAN", help="预览并写入新的 JSON 计划；不修改文档")
    args = parser.parse_args()
    if bool(args.manifest) == bool(args.apply or args.verify):
        parser.error("预览需要清单；--apply/--verify 不接受清单位置参数")
    root = args.root.resolve()
    try:
        if args.apply or args.verify:
            name = args.apply or args.verify
            plan = json.loads(read_text(repository_path(root, name)))
            if not isinstance(plan, dict):
                raise ValueError("计划必须是 JSON 对象")
            if args.apply:
                apply_plan(root, plan, name)
                print(f"拆分完成；记录: {plan['record']}")
            else:
                verify_plan(root, plan, name)
                print("验证通过：文件哈希、本地链接/锚点与拆分记录一致。")
        else:
            manifest = json.loads(read_text(repository_path(root, args.manifest)))
            plan = build_plan(root, manifest, args.manifest)
            print(show_diff(root, plan, args.plan or "PLAN.json"), end="")
            if args.plan:
                target = repository_path(root, args.plan)
                reserved = set(plan["inputs"]) | set(plan["changes"]) | {args.manifest, plan["record"]}
                if target.suffix != ".json" or args.plan in reserved:
                    raise ValueError("计划必须使用独立的 .json 路径")
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("x", encoding="utf-8") as stream:
                    json.dump(plan, stream, ensure_ascii=False, indent=2)
                    stream.write("\n")
                print(f"计划已保存: {args.plan}")
            print(f"预览完成，文档未修改；拟生成记录: {plan['record']}")
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"拆分失败: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
