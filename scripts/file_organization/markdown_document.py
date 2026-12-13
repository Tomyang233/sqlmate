"""Markdown 章节与本地链接定位；保留原文偏移，不修改正文。"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class Section:
    title: str
    path: str
    level: int
    start: int  # zero-based inclusive line
    heading_end: int
    end: int  # exclusive line
    anchor: str


def mask_code(text: str, *, inline: bool = True) -> str:
    """屏蔽 fenced/indented code、行内代码与 HTML 注释，保持字符偏移。"""
    lines = text.splitlines(keepends=True)
    fence = ""
    width = 0
    masked: list[str] = []
    frontmatter = bool(lines and lines[0].strip() == "---")
    for index, line in enumerate(lines):
        if frontmatter:
            masked.append(re.sub(r"[^\r\n]", " ", line))
            if index and line.strip() in {"---", "..."}:
                frontmatter = False
            continue
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line.rstrip("\r\n"))
        hidden = bool(fence) or line.startswith(("    ", "\t"))
        if fence:
            if marker and marker[1][0] == fence and len(marker[1]) >= width and not marker[2].strip():
                fence = ""
        elif marker:
            # Backtick fence info strings cannot contain backticks.
            if marker[1][0] != "`" or "`" not in marker[2]:
                fence, width = marker[1][0], len(marker[1])
                hidden = True
        masked.append(re.sub(r"[^\r\n]", " ", line) if hidden else line)
    result = "".join(masked)
    result = re.sub(r"<!--.*?-->", lambda m: re.sub(r"[^\r\n]", " ", m[0]), result, flags=re.S)
    # Inline spans may contain line breaks; match a closing run of the same width.
    if inline:
        result = re.sub(r"(`+)(?!`)(.*?)(?<!`)\1(?!`)",
                        lambda m: re.sub(r"[^\r\n]", " ", m[0]), result, flags=re.S)
    return result


def slug(title: str) -> str:
    """项目使用的 GFM 风格锚点：保留 Unicode 字母/数字、连字符与下划线。"""
    title = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", title)
    title = re.sub(r"<[^>]*>", "", title).replace("`", "")
    title = title.lower()
    return "".join(
        "-" if ch.isspace() else ch
        for ch in title
        if ch.isspace() or ch in "-_" or unicodedata.category(ch)[0] in "LNM"
    )


def sections(text: str) -> list[Section]:
    lines = text.splitlines(keepends=True)
    # Only mask block code here: inline code remains part of the heading title.
    masked = mask_code(text, inline=False).splitlines(keepends=True)
    found: list[tuple[int, int, int, str]] = []
    for index, line in enumerate(lines):
        visible = masked[index].strip()
        if not visible:
            continue
        atx = re.match(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?)|[ \t]*)$", line.rstrip("\r\n"))
        if atx:
            title = re.sub(r"[ \t]+#+[ \t]*$", "", atx[2] or "").strip()
            found.append((index, index + 1, len(atx[1]), title))
            continue
        if index and re.fullmatch(r" {0,3}(=+|-+)[ \t]*", line.rstrip("\r\n")):
            previous = lines[index - 1].strip()
            if masked[index - 1].strip() and not re.match(r"(?:#|>|[-*+]\s|\d+[.)]\s)", previous):
                if not found or found[-1][1] <= index - 1:
                    found.append((index - 1, index + 1, 1 if visible[0] == "=" else 2, previous))
    result: list[Section] = []
    stack: list[tuple[int, str]] = []
    used: set[str] = set()
    for number, (start, heading_end, level, title) in enumerate(found):
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        base = slug(title)
        anchor, suffix = base, 0
        while anchor in used:
            suffix += 1
            anchor = f"{base}-{suffix}"
        used.add(anchor)
        end = next((other[0] for other in found[number + 1:] if other[2] <= level), len(lines))
        result.append(Section(title, " > ".join(t for _, t in stack), level,
                              start, heading_end, end, anchor))
    return result


def select_section(text: str, path: str) -> Section:
    matches = [section for section in sections(text) if section.path == path]
    if len(matches) != 1:
        raise ValueError(f"标题路径必须唯一命中（实际 {len(matches)}）: {path}")
    return matches[0]


@dataclass(frozen=True)
class Link:
    start: int
    end: int
    target: str


def links(text: str) -> list[Link]:
    """定位 inline/image 链接与 reference 定义的 URL；不扫描代码示例。"""
    visible = mask_code(text)
    starts = [m.end() for m in re.finditer(r"(?<!\\)\]\([ \t\r\n]*", visible)]
    starts += [m.end() for m in re.finditer(r"^ {0,3}\[[^\]\n]+\]:[ \t]*", visible, re.M)]
    result: list[Link] = []
    for start in sorted(set(starts)):
        if start >= len(text):
            continue
        if text[start] == "<":
            end = text.find(">", start + 1)
            if end == -1:
                raise ValueError("未闭合的链接目标")
            start += 1
        else:
            end, depth = start, 0
            while end < len(text):
                char = text[end]
                if char == "\\":
                    raise ValueError("链接 URL 含反斜杠转义，请先改为百分号编码")
                if char.isspace() or (char == ")" and depth == 0):
                    break
                if char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
                end += 1
            if depth:
                raise ValueError("链接目标括号未闭合")
        if end > start:
            result.append(Link(start, end, text[start:end]))
    return result
