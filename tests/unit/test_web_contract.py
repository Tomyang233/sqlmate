"""阶段 8.1：在线 API 契约文档与常量一致。"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from sqlmate.web import contract
from sqlmate.web.sessions import session_graph

DOC = Path(__file__).resolve().parents[2] / "docs" / "architecture" / "api-contract.md"
APP = Path(contract.__file__).with_name("app.py")

_FIRST_CELL_CODE = re.compile(r"`([a-z_]+)`")


def _table_tokens(heading: str) -> set[str]:
    """取 `heading` 小节内首列行内代码标识符，用于比对常量集合。"""
    lines = DOC.read_text(encoding="utf-8").splitlines()
    assert heading in lines, f"契约文档缺少小节：{heading}"
    tokens: set[str] = set()
    for line in lines[lines.index(heading) + 1 :]:
        stripped = line.strip()
        if stripped.startswith("## "):
            break
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) < 2:
            continue
        match = _FIRST_CELL_CODE.fullmatch(cells[0])
        if match:
            tokens.add(match.group(1))
    return tokens


def test_doc_sse_events_match_constants() -> None:
    assert _table_tokens("## SSE 事件") == set(contract.SSE_EVENTS)


def test_doc_error_codes_match_constants() -> None:
    assert _table_tokens("## 错误码") == set(contract.ERROR_CODES)


def test_graph_errors_use_declared_codes() -> None:
    for name in dir(session_graph):
        value = getattr(session_graph, name)
        if isinstance(value, type) and issubclass(value, session_graph.SessionGraphError):
            assert value.code in contract.ERROR_CODES


def test_app_emits_events_through_constants_only() -> None:
    tree = ast.parse(APP.read_text(encoding="utf-8"))
    literals = [
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "sse_event"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ]
    assert literals == []
