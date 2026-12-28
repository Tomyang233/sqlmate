"""图编排边界（D16 / 阶段 7.3）：评测链路与 agent 内核不得导入图编排。

在线入口与评测入口必须分离；若 graph 渗入 runner / agent，工程迁移就会
污染模型对照与 EX 口径。静态扫描在改导入时先失败。
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Iterator

SQLMATE_DIR = Path(__file__).resolve().parents[2] / "sqlmate"
FORBIDDEN = ("sqlmate.orchestration", "langgraph")


def _imports(path: Path) -> Iterator[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module


def test_evaluation_and_agent_never_import_graph_orchestration() -> None:
    offenders: list[str] = []
    for package in ("evaluation", "agent"):
        for path in sorted((SQLMATE_DIR / package).rglob("*.py")):
            for module in _imports(path):
                if module.startswith(FORBIDDEN):
                    offenders.append(f"{path.relative_to(SQLMATE_DIR)}: {module}")
    assert offenders == []


def test_planning_runtime_has_no_evaluation_inputs() -> None:
    runtime_paths = [
        SQLMATE_DIR / "agent/planning/loop.py",
        SQLMATE_DIR / "agent/planning/tools.py",
        SQLMATE_DIR / "orchestration/graph.py",
    ]
    for path in runtime_paths:
        assert all("evaluation" not in module.split(".") for module in _imports(path))
        tree = ast.parse(path.read_text(encoding="utf-8"))
        forbidden = {"gold_sql", "gold", "ex", "sample_label", "intent_gold"}
        arguments = {node.arg.lower() for node in ast.walk(tree) if isinstance(node, ast.arg)}
        text_fields = {
            node.value.lower() for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        assert not forbidden & (arguments | text_fields), path
