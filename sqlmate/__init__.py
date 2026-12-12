"""sqlmate 核心包。"""

from .evaluation.adjudication.compare import CompareResult, compare_result_sets
from .evaluation.results import EvalItem
from .evaluation.runner import evaluate_file
from .execution.sandbox import SandboxResult, execute_sql

__all__ = [
    "CompareResult",
    "EvalItem",
    "SandboxResult",
    "compare_result_sets",
    "evaluate_file",
    "execute_sql",
]
