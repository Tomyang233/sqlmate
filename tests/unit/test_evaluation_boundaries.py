"""防止职责模块重新依赖批量调度，并保留已发布的导入入口。"""
import ast
from importlib.util import resolve_name
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ('module', 'forbidden'),
    [
        ('results', {'runner', 'records', 'single_case', 'summary', 'clarify'}),
        ('records', {'runner', 'single_case', 'summary', 'clarify'}),
        ('summary', {'runner', 'records', 'single_case', 'clarify'}),
        ('single_case', {'runner', 'summary', 'clarify'}),
        ('clarify.clarify_eval', {'runner', 'single_case', 'summary'}),
    ],
)
def test_evaluation_dependencies_point_toward_contracts(module, forbidden):
    root = Path(__file__).resolve().parents[2] / 'sqlmate' / 'evaluation'
    source = root.joinpath(*module.split('.')).with_suffix('.py')
    package = ('sqlmate.evaluation.' + module).rsplit('.', 1)[0]
    dependencies = set()
    for node in ast.walk(ast.parse(source.read_text(encoding='utf-8'))):
        if isinstance(node, ast.Import):
            dependencies.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            target = '.' * node.level + (node.module or '')
            target = resolve_name(target, package) if node.level else target
            dependencies.add(target)
            dependencies.update(f'{target}.{alias.name}' for alias in node.names)
    for dependency in dependencies:
        for name in forbidden:
            prefix = f'sqlmate.evaluation.{name}'
            assert dependency != prefix and not dependency.startswith(prefix + '.'), (
                f'{module} must not depend on {dependency}'
            )


def test_existing_public_imports_use_the_extracted_implementations():
    import sqlmate
    from sqlmate.evaluation import records, results, runner, single_case, summary

    assert sqlmate.EvalItem is runner.EvalItem is results.EvalItem
    assert sqlmate.evaluate_file is runner.evaluate_file
    assert runner.evaluate_one is single_case.evaluate_one
    assert runner.build_attempt is records.build_attempt
    assert runner.item_from_record is records.item_from_record
    assert runner.summarize is summary.summarize
