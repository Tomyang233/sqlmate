"""按冻结计划拆分文档：构造内容、重定向链接、校验与可回滚写入。"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shlex
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from .markdown_document import Section, links, mask_code, sections, select_section

VERSION = 1


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def repository_path(root: Path, value: str) -> Path:
    """仅允许根目录内普通路径，拒绝保护区与符号链接。"""
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError(f"需要仓库相对路径: {value}")
    if path.as_posix() != value:
        raise ValueError(f"路径必须规范化（去掉 ./、重复分隔符等）: {value}")
    if any(part == ".git" or part.startswith(".env") for part in path.parts):
        raise ValueError(f"受保护路径: {value}")
    if path.parts[:2] == ("data", "raw"):
        raise ValueError(f"只读快照不可用于文档整理: {value}")
    target = root / path
    if any(p.is_symlink() for p in (target, *target.parents)):
        raise ValueError(f"不支持符号链接: {value}")
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"路径越界: {value}")
    return target


def read_text(path: Path) -> str:
    # Do not normalize CRLF: plan hashes describe exact UTF-8 bytes.
    return path.read_bytes().decode("utf-8")


def scan_documents(root: Path, scopes: list[str]) -> list[str]:
    found: set[str] = set()
    for scope in scopes:
        path = repository_path(root, scope)
        if not path.exists():
            raise ValueError(f"链接扫描范围不存在: {scope}")
        candidates = path.rglob("*.md") if path.is_dir() else [path]
        for candidate in candidates:
            relative = candidate.relative_to(root).as_posix()
            repository_path(root, relative)
            if candidate.suffix.lower() != ".md":
                raise ValueError(f"扫描范围仅支持 Markdown: {relative}")
            found.add(relative)
    return sorted(found)


def local_target(root: Path, origin: str, target: str) -> tuple[str, str] | None:
    url = urlsplit(target)
    if url.scheme or url.netloc:
        return None
    raw_path = unquote(url.path)
    candidate = (root / origin).parent / raw_path if raw_path else root / origin
    # A root-relative web URL is ambiguous in a local repository.
    if raw_path.startswith("/"):
        raise ValueError(f"不支持站点根相对链接: {origin}: {target}")
    relative = Path(os.path.normpath(candidate)).relative_to(root).as_posix()
    repository_path(root, relative)
    return relative, unquote(url.fragment)


def rewrite_links(
    root: Path, text: str, origin: str, destination: str,
    redirects: dict[tuple[str, str], tuple[str, str]],
) -> str:
    for link in reversed(links(text)):
        local = local_target(root, origin, link.target)
        if local is None:
            continue
        target, anchor = redirects.get(local, local)
        url = urlsplit(link.target)
        # Preserve unchanged URLs byte-for-byte, including their encoding.
        if origin == destination and (target, anchor) == local:
            continue
        path = "" if target == destination and anchor else os.path.relpath(target, str(Path(destination).parent))
        updated = urlunsplit(("", "", quote(path, safe="/._-~"), url.query, quote(anchor, safe="-._~")))
        text = text[:link.start] + updated + text[link.end:]
    return text


def validate_links(root: Path, documents: dict[str, str]) -> dict[str, str]:
    """验证所有候选文档的本地链接，并记录未写入 Markdown 依赖的哈希。"""
    dependencies: dict[str, str] = {}
    for source, text in documents.items():
        for link in links(text):
            local = local_target(root, source, link.target)
            if local is None:
                continue
            target, anchor = local
            path = repository_path(root, target)
            if target not in documents and not path.exists():
                raise ValueError(f"断链: {source} -> {link.target}")
            if anchor and path.suffix.lower() == ".md":
                target_text = documents[target] if target in documents else read_text(path)
                if target not in documents:
                    dependencies[target] = digest(target_text)
                if anchor not in {section.anchor for section in sections(target_text)}:
                    raise ValueError(f"锚点不存在: {source} -> {link.target}")
    return dependencies


def relocated_section(text: str, selected: Section) -> tuple[str, list[Section]]:
    """选中标题统一变为 H2，子标题保持相对层级；正文原样保留。"""
    lines = text.splitlines(keepends=True)
    children = [s for s in sections(text) if selected.start <= s.start < selected.end]
    edits = {s.start: s for s in children}
    output: list[str] = []
    index = selected.start
    while index < selected.end:
        if index in edits:
            section = edits[index]
            level = section.level - selected.level + 2
            if level > 6:
                raise ValueError(f"搬迁后标题超过 H6: {section.path}")
            newline = "\r\n" if lines[section.start].endswith("\r\n") else "\n"
            output.append("#" * level + " " + section.title + newline)
            index = section.heading_end
        else:
            output.append(lines[index])
            index += 1
    return "".join(output), children


def build_plan(root: Path, manifest: Any, manifest_path: str) -> dict[str, Any]:
    if not isinstance(manifest, dict):
        raise ValueError("清单必须是 JSON 对象")
    if set(manifest) - {"source", "outputs", "source_replacement", "update_links_in", "record"}:
        raise ValueError("清单包含未知字段")
    source = manifest["source"]
    if not isinstance(source, str) or Path(source).suffix != ".md":
        raise ValueError("source 必须是 Markdown 路径")
    original = read_text(repository_path(root, source))
    if manifest.get("source_replacement", "link") != "link":
        raise ValueError("目前只支持 source_replacement=link")
    # Reference definitions can be shared across section boundaries. Do not silently
    # strand them; incoming reference links in other documents are supported.
    visible = mask_code(original)
    if re.search(r"^ {0,3}\[[^\]\n]+\]:", visible, re.M):
        raise ValueError("源文档含引用式链接或脚注定义，请先改为行内链接再拆分")
    if re.search(r"<(?:a|h[1-6])\b", visible, re.I):
        raise ValueError("源文档含 HTML 锚点/标题，请先改为 Markdown 标题")
    outputs = manifest["outputs"]
    if not isinstance(outputs, list) or not outputs:
        raise ValueError("outputs 必须是非空列表")
    scopes = manifest.get("update_links_in", [source])
    if not isinstance(scopes, list) or not all(isinstance(s, str) for s in scopes):
        raise ValueError("update_links_in 必须是路径列表")
    inventory = scan_documents(root, scopes)
    originals = {name: read_text(repository_path(root, name)) for name in set(inventory) | {source}}
    targets: dict[str, str] = {}
    redirects: dict[tuple[str, str], tuple[str, str]] = {}
    chosen: list[tuple[Section, str]] = []
    mappings: list[dict[str, Any]] = []
    for output in outputs:
        if not isinstance(output, dict) or set(output) != {"path", "title", "sections"}:
            raise ValueError("每个 output 必须包含 path/title/sections")
        destination, title = output["path"], output["title"]
        if not isinstance(destination, str) or Path(destination).suffix != ".md":
            raise ValueError("目标必须为 Markdown 路径")
        if destination in targets or destination in originals or repository_path(root, destination).exists():
            raise ValueError(f"目标重复或已存在: {destination}")
        if not isinstance(title, str) or not title.strip() or "\n" in title or "\r" in title:
            raise ValueError("文档 title 必须为非空单行")
        requested = output["sections"]
        if not isinstance(requested, list) or not requested or not all(isinstance(v, str) for v in requested):
            raise ValueError("sections 必须是非空标题路径列表")
        content = f"# {title}\n\n"
        moved_headings: list[Section] = []
        for name in requested:
            selected = select_section(original, name)
            if any(selected.start < previous.end and previous.start < selected.end for previous, _ in chosen):
                raise ValueError(f"章节选择重叠或重复: {name}")
            chosen.append((selected, destination))
            block, children = relocated_section(original, selected)
            content += block
            if not content.endswith("\n"):
                content += "\n"
            content += "\n"
            moved_headings.extend(children)
            mappings.append({"section": name, "source_start": selected.start + 1,
                             "source_end": selected.end, "destination": destination,
                             "original_sha256": digest("".join(original.splitlines(keepends=True)[selected.start:selected.end]))})
        new_headings = sections(content)[1:]
        if len(new_headings) != len(moved_headings):
            raise ValueError("标题转换不一致，拒绝生成计划")
        for old, new in zip(moved_headings, new_headings):
            redirects[(source, old.anchor)] = (destination, new.anchor)
        targets[destination] = content
    lines = original.splitlines(keepends=True)
    changed_source = original
    for selected, destination in sorted(chosen, key=lambda pair: pair[0].start, reverse=True):
        header = "".join(lines[selected.start:selected.heading_end])
        anchor = redirects[(source, selected.anchor)][1]
        relative = quote(os.path.relpath(destination, str(Path(source).parent)), safe="/._-~")
        replacement = header.rstrip("\r\n") + f"\n\n详见 [迁移后的章节]({relative}#{quote(anchor, safe='-._~')})。\n\n"
        start = sum(map(len, lines[:selected.start]))
        end = sum(map(len, lines[:selected.end]))
        changed_source = changed_source[:start] + replacement + changed_source[end:]
    retained = [s for s in sections(original) if not any(c.start < s.start < c.end for c, _ in chosen)]
    current = sections(changed_source)
    if len(retained) != len(current):
        raise ValueError("源文件标题转换不一致")
    for old, new in zip(retained, current):
        redirects.setdefault((source, old.anchor), (source, new.anchor))
    candidates = {**originals, source: changed_source, **targets}
    candidates = {
        name: rewrite_links(root, content, source if name in targets else name, name, redirects)
        for name, content in candidates.items()
    }
    dependencies = validate_links(root, candidates)
    record = manifest.get("record", f"docs/maintenance/records/{Path(manifest_path).stem}.md")
    if not isinstance(record, str) or Path(record).suffix != ".md":
        raise ValueError("record 必须是 Markdown 路径")
    if record in candidates or repository_path(root, record).exists():
        raise ValueError(f"记录目标已存在或冲突: {record}")
    changes = {name: {"before": digest(originals[name]) if name in originals else None,
                      "after": digest(content), "content": content}
               for name, content in sorted(candidates.items()) if name not in originals or originals[name] != content}
    return {
        "version": VERSION, "manifest_path": manifest_path, "manifest": manifest,
        "inventory": inventory, "scopes": scopes,
        "inputs": {name: digest(text) for name, text in sorted(originals.items())},
        "dependencies": dependencies, "changes": changes, "record": record, "sections": mappings,
        "anchors": [{"from": list(old), "to": list(new)} for old, new in sorted(redirects.items())],
    }


def show_diff(root: Path, plan: dict[str, Any], plan_path: str = "PLAN.json") -> str:
    result = "".join(
        "".join(difflib.unified_diff(
            read_text(repository_path(root, name)).splitlines(keepends=True) if change["before"] else [],
            change["content"].splitlines(keepends=True), fromfile=name, tofile=name,
        )) for name, change in plan["changes"].items()
    )
    return result + "".join(difflib.unified_diff(
        [], record_text(plan, plan_path).splitlines(keepends=True),
        fromfile=plan["record"], tofile=plan["record"],
    ))


def plan_id(plan: dict[str, Any]) -> str:
    return digest(json.dumps(plan, sort_keys=True, ensure_ascii=False))


def record_text(plan: dict[str, Any], plan_path: str) -> str:
    lines = ["# 文档拆分记录", "", f"计划指纹：`{plan_id(plan)}`", "",
             f"来源：`{plan['manifest']['source']}`", f"清单：`{plan['manifest_path']}`",
             f"原文件备份与 diff：`artifacts/doc-splits/{plan_id(plan)}/`", "",
             "## 章节映射", ""]
    for entry in plan["sections"]:
        lines.append(f"- {entry['section']}（原 {entry['source_start']}–{entry['source_end']} 行） → `{entry['destination']}`；原文 SHA256 `{entry['original_sha256']}`")
    lines += ["", "## 文件校验", "", "| 文件 | 修改前 SHA256 | 修改后 SHA256 |", "|---|---|---|"]
    for name, change in plan["changes"].items():
        lines.append(f"| `{name}` | `{change['before'] or 'new'}` | `{change['after']}` |")
    lines += ["", "## 锚点映射", ""]
    for item in plan["anchors"]:
        if item["from"] != item["to"]:
            lines.append(f"- `{item['from'][0]}#{item['from'][1]}` → `{item['to'][0]}#{item['to'][1]}`")
    lines += ["", "## 验证", "", "已按计划重新构造内容，章节无重叠，写入前后内容哈希与本地链接/锚点校验通过。",
              "仅覆盖清单指定的链接扫描范围；未改写正文语义。", "", "```bash",
              f"python -m scripts.file_organization.split_document {shlex.quote(plan['manifest_path'])} --plan {shlex.quote(plan_path)}",
              f"python -m scripts.file_organization.split_document --apply {shlex.quote(plan_path)}",
              f"python -m scripts.file_organization.split_document --verify {shlex.quote(plan_path)}", "```", ""]
    return "\n".join(lines)


def atomic_write(path: Path, content: bytes, mode: int | None = None) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=".doc-split-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode if mode is not None else 0o644)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def verify_plan(root: Path, plan: dict[str, Any], plan_path: str, *, require_record: bool = True) -> None:
    if plan.get("version") != VERSION:
        raise ValueError("不支持的计划版本")
    texts: dict[str, str] = {}
    for name, expected in {**plan["inputs"], **plan["dependencies"]}.items():
        if name not in plan["changes"]:
            text = read_text(repository_path(root, name))
            if digest(text) != expected:
                raise ValueError(f"未修改文档或锚点依赖已变化: {name}")
            texts[name] = text
    for name, change in plan["changes"].items():
        text = read_text(repository_path(root, name))
        if digest(text) != change["after"] or digest(change["content"]) != change["after"]:
            raise ValueError(f"文件与计划不一致: {name}")
        texts[name] = text
    validate_links(root, texts)
    if require_record and read_text(repository_path(root, plan["record"])) != record_text(plan, plan_path):
        raise ValueError("拆分记录与计划不一致")


def save_backups(root: Path, plan: dict[str, Any], plan_path: str) -> None:
    """写入前保留恢复材料；失败时也保留，便于人工检查或处理中断。"""
    directory = f"artifacts/doc-splits/{plan_id(plan)}"
    files: dict[str, bytes] = {
        "diff.patch": show_diff(root, plan, plan_path).encode("utf-8"),
        "plan.json": (json.dumps(plan, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    }
    for name, change in plan["changes"].items():
        if change["before"] is not None:
            files[f"before/{name}"] = repository_path(root, name).read_bytes()
    for name, content in files.items():
        path = repository_path(root, f"{directory}/{name}")
        if path.exists():
            if path.read_bytes() != content:
                raise ValueError(f"已有备份与计划不符: {path.relative_to(root)}")
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(content)


def apply_plan(root: Path, plan: dict[str, Any], plan_path: str) -> None:
    if plan.get("version") != VERSION:
        raise ValueError("不支持的计划版本")
    if scan_documents(root, plan["scopes"]) != plan["inventory"]:
        raise ValueError("扫描范围文件清单已变化，请重新预览")
    for name, expected in {**plan["inputs"], **plan["dependencies"]}.items():
        if digest(read_text(repository_path(root, name))) != expected:
            raise ValueError(f"文件已变化，请重新预览: {name}")
    manifest_file = repository_path(root, plan["manifest_path"])
    manifest = json.loads(read_text(manifest_file))
    # Rebuild, rather than trust editable planned write paths/content.
    if build_plan(root, manifest, plan["manifest_path"]) != plan:
        raise ValueError("清单或计划已变化，请重新预览")
    save_backups(root, plan, plan_path)
    contents = {name: change["content"] for name, change in plan["changes"].items()}
    contents[plan["record"]] = record_text(plan, plan_path)
    backups: dict[Path, tuple[bytes, int] | None] = {}
    created_dirs: list[Path] = []
    written: list[Path] = []
    try:
        # Stage and recheck the complete proposed document set before replacing files.
        with tempfile.TemporaryDirectory(prefix="doc-split-stage-", dir=root) as staging:
            for index, content in enumerate(contents.values()):
                Path(staging, str(index)).write_bytes(content.encode("utf-8"))
            validate_links(root, {name: item["content"] for name, item in plan["changes"].items()})
            for name, content in contents.items():
                path = repository_path(root, name)
                backups[path] = (path.read_bytes(), path.stat().st_mode & 0o777) if path.exists() else None
                missing = [parent for parent in path.parents if parent != root and not parent.exists()]
                for parent in reversed(missing):
                    parent.mkdir()
                    created_dirs.append(parent)
                previous = backups[path]
                atomic_write(path, content.encode("utf-8"), previous[1] if previous else None)
                written.append(path)
            verify_plan(root, plan, plan_path)
    except BaseException:
        for path in reversed(written):
            previous = backups[path]
            if previous is None:
                path.unlink()
            else:
                atomic_write(path, previous[0], previous[1])
        for directory in reversed(created_dirs):
            directory.rmdir()
        raise
