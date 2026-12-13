"""按完整标题路径列出或读取 Markdown 章节，不读取无关文件。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .document_split import read_text, repository_path
from .markdown_document import sections, select_section

ROOT = Path(__file__).resolve().parents[2]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("document")
    parser.add_argument("--root", type=Path, default=ROOT, help="仓库根目录，默认自动定位")
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--list", action="store_true", help="列出标题路径与行范围")
    actions.add_argument("--section", action="append", help="完整标题路径；可重复指定，包含子章节")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = parser.parse_args()
    try:
        path = repository_path(args.root.resolve(), args.document)
        if path.suffix != ".md":
            raise ValueError("只支持 .md 文档")
        text = read_text(path)
        selected = sections(text) if args.list else [select_section(text, name) for name in args.section]
        entries = []
        for section in selected:
            entry = {"path": section.path, "level": section.level, "start": section.start + 1,
                     "end": section.end, "anchor": section.anchor}
            if not args.list:
                entry["content"] = "".join(text.splitlines(keepends=True)[section.start:section.end])
            entries.append(entry)
        if args.json:
            print(json.dumps(entries, ensure_ascii=False, indent=2))
        else:
            for entry in entries:
                print(f"{entry['path']}  [H{entry['level']}, {entry['start']}–{entry['end']}, #{entry['anchor']}]")
                if "content" in entry:
                    print(entry["content"], end="" if str(entry["content"]).endswith("\n") else "\n")
        return 0
    except (OSError, ValueError) as exc:
        print(f"读取失败: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
