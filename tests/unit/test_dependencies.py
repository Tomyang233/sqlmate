"""依赖声明闸门：图编排依赖必须直接声明并锁版本，不能靠传递安装（D16 / 阶段 7.3）。"""

from __future__ import annotations

import re
from importlib.metadata import version
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def _declared() -> dict[str, str]:
    """从 pyproject 的 [project].dependencies 里取出包名 → 版本约束。"""
    text = PYPROJECT.read_text(encoding="utf-8")
    block = re.search(r"^dependencies = \[(.*?)^\]", text, re.MULTILINE | re.DOTALL)
    assert block is not None, "pyproject.toml 缺少 [project].dependencies"
    declared: dict[str, str] = {}
    for line in block.group(1).splitlines():
        match = re.match(r'\s*"([A-Za-z0-9_.-]+)([^"]*)"', line)
        if match is not None:
            declared[match.group(1)] = match.group(2)
    return declared


def test_langgraph_is_direct_pinned_dependency():
    declared = _declared()
    assert "langgraph" in declared, "langgraph 必须是直接依赖"
    assert declared["langgraph"].startswith("=="), "langgraph 必须锁定版本"
    assert "langgraph-checkpoint-postgres" in declared, "PG checkpointer 必须是直接依赖"


def test_langgraph_installed_matches_pin():
    declared = _declared()
    assert version("langgraph") == declared["langgraph"].removeprefix("==")
    assert version("langgraph-checkpoint-postgres")
