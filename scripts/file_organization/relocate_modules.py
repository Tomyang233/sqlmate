"""按 JSON moves 映射搬迁普通 Python 模块；默认仅预览，不改业务代码。

uv run python -m scripts.file_organization.relocate_modules relocation.json [--apply]
清单示例：{"moves": {"sqlmate/agent/foo.py": "sqlmate/agent/feature/foo.py"}}
仅扫描 sqlmate/、tests/、scripts/；不支持搬迁包 __init__.py、覆盖或交换文件。
特殊字符串引用、资源相对路径和导入中的注释需人工处理后重试。
"""
from __future__ import annotations

import argparse
import ast
import difflib
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCOPES = ("sqlmate", "tests", "scripts")


def module_name(path: Path) -> str:
    return ".".join(path.with_suffix("").parts)


def read_moves(root: Path, manifest: Path) -> dict[Path, Path]:
    raw = json.loads(manifest.read_text(encoding="utf-8"))["moves"]
    if not isinstance(raw, dict) or not raw:
        raise ValueError("moves 必须是非空的源路径 → 目标路径对象")
    moves = {}
    for source, target in raw.items():
        paths = [Path(source), Path(target)]
        for path in paths:
            if (path.is_absolute() or ".." in path.parts or path.suffix != ".py"
                    or path.parts[0] not in SCOPES or path.name == "__init__.py"
                    or not all(part.isidentifier() for part in path.with_suffix("").parts)):
                raise ValueError(f"不支持的模块路径：{path}")
            if any(p.is_symlink() for p in [root / path, *(root / path).parents]):
                raise ValueError(f"不支持符号链接：{path}")
        src, dst = paths
        if not (root / src).is_file() or (root / dst).exists():
            raise ValueError(f"源文件不存在或目标已存在：{src} → {dst}")
        for parent in dst.parents:
            if parent == Path("."):
                continue
            if (root / parent).is_file():
                raise ValueError(f"目标父路径是文件：{parent}")
            peer = parent.with_suffix(".py")
            if (root / peer).exists() and str(peer) not in raw:
                raise ValueError(f"目标包与现有模块重名：{peer}")
        moves[src] = dst
    if len(set(moves.values())) != len(moves):
        raise ValueError("多个模块不能搬到同一目标")
    return moves


def rewrite(text: str, source: Path, target: Path, mapping: dict[str, str]) -> tuple[str, list[str]]:
    tree = ast.parse(text)
    lines = text.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line.encode("utf-8")))
    data = text.encode("utf-8")
    edits = []
    issues = []
    package = module_name(source.parent / "placeholder").rsplit(".", 1)[0]
    moved = source != target
    for node in ast.walk(tree):
        location = f"{source}:{getattr(node, 'lineno', 1)}"
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if any(old in node.value or old.replace(".", "/") in node.value for old in mapping):
                issues.append(f"{location}：字符串含旧模块引用，请检查")
        if moved and isinstance(node, ast.Name) and node.id == "__file__":
            issues.append(f"{location}：搬迁模块使用 __file__，请检查资源路径")
        replacement = None
        if isinstance(node, ast.Import):
            if any(alias.name in mapping for alias in node.names):
                if any(alias.name in mapping and not alias.asname for alias in node.names):
                    issues.append(f"{location}：无别名的 import 会改变绑定，请先改为显式别名")
                    continue
                replacement = "import " + ", ".join(
                    mapping.get(a.name, a.name) + (f" as {a.asname}" if a.asname else "")
                    for a in node.names
                )
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = importlib.util.resolve_name("." * node.level + base, package)
            changed = base in mapping or any(f"{base}.{a.name}" in mapping for a in node.names)
            if not changed and not (moved and node.level):
                continue
            if any(a.name == "*" for a in node.names):
                issues.append(f"{location}：不自动修改星号导入")
                continue
            parts = []
            for alias in node.names:
                child = f"{base}.{alias.name}"
                if child in mapping:
                    new_base, name = mapping[child].rsplit(".", 1)
                    binding = alias.asname or alias.name
                    suffix = f" as {binding}" if name != binding or alias.asname else ""
                else:
                    new_base, name = mapping.get(base, base), alias.name
                    suffix = f" as {alias.asname}" if alias.asname else ""
                parts.append(f"from {new_base} import {name}{suffix}")
            replacement = "; ".join(parts)
        if replacement is not None:
            # ast.parse supplies positions for import statements; make that invariant explicit.
            assert isinstance(node, (ast.Import, ast.ImportFrom))
            assert node.end_lineno is not None and node.end_col_offset is not None
            start = offsets[node.lineno - 1] + node.col_offset
            end = offsets[node.end_lineno - 1] + node.end_col_offset
            if b"#" in data[start:end]:
                issues.append(f"{location}：导入内部有注释，请先手动整理")
                continue
            edits.append((start, end, replacement.encode("utf-8")))
    for start, end, value in sorted(edits, reverse=True):
        data = data[:start] + value + data[end:]
    result = data.decode("utf-8")
    ast.parse(result)
    return result, issues


def plan(root: Path, moves: dict[Path, Path]) -> tuple[dict[Path, str], list[str]]:
    mapping = {module_name(src): module_name(dst) for src, dst in moves.items()}
    updates, issues = {}, []
    for scope in SCOPES:
        for file in sorted((root / scope).rglob("*.py")):
            if any(p.is_symlink() for p in [file, *file.parents]):
                raise ValueError(f"扫描范围内存在符号链接：{file}")
            src = file.relative_to(root)
            dst = moves.get(src, src)
            before = file.read_bytes().decode("utf-8")
            after, warnings = rewrite(before, src, dst, mapping)
            issues.extend(warnings)
            if before != after or src != dst:
                updates[src] = after
                print(f"{src} → {dst}")
                print("".join(difflib.unified_diff(
                    before.splitlines(keepends=True), after.splitlines(keepends=True),
                    fromfile=str(src), tofile=str(dst),
                )), end="")
    return updates, issues


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--apply", action="store_true", help="执行已预览的搬迁；请先保存当前工作")
    args = parser.parse_args()
    try:
        moves = read_moves(ROOT, args.manifest)
        updates, issues = plan(ROOT, moves)
        if issues:
            print("\n需人工处理（本次不写入）：\n" + "\n".join(issues))
            return 1
        if not args.apply:
            print("\n预览完成，未修改文件。另请检查配置、文档和动态构造的模块路径。")
            return 0
        # 所有解析和冲突检查完成后再写入；不自动提交或回滚用户文件。
        for src, content in updates.items():
            dst = moves.get(src, src)
            destination = ROOT / dst
            new_parents = [parent for parent in dst.parents
                           if parent != Path(".") and not (ROOT / parent).exists()]
            destination.parent.mkdir(parents=True, exist_ok=True)
            for parent in new_parents:
                if parent == Path("."):
                    break
                init = ROOT / parent / "__init__.py"
                if not init.exists():
                    init.touch()
            destination.write_bytes(content.encode("utf-8"))
            if src != dst:
                destination.chmod((ROOT / src).stat().st_mode & 0o777)
        for src in moves:
            (ROOT / src).unlink()
        print("搬迁完成；请检查 diff、配置和文档引用，并运行项目验证。")
        return 0
    except (ValueError, KeyError, TypeError, OSError, SyntaxError, ImportError) as exc:
        print(f"搬迁失败：{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
