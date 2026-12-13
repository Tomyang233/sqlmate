import json
from pathlib import Path

import pytest

from scripts.file_organization.relocate_modules import read_moves, rewrite


MAPPING = {"sqlmate.agent.foo": "sqlmate.agent.feature.foo"}


def test_moved_module_keeps_relative_import_target_and_comments():
    result, issues = rewrite(
        'from .generate import generate_sql  # 保留\n',
        Path('sqlmate/agent/foo.py'), Path('sqlmate/agent/feature/foo.py'), MAPPING,
    )
    assert result == 'from sqlmate.agent.generate import generate_sql  # 保留\n'
    assert not issues


def test_parent_import_preserves_local_binding():
    result, issues = rewrite(
        'from sqlmate.agent import foo as repair, generate\n',
        Path('tests/unit/test_foo.py'), Path('tests/unit/test_foo.py'), MAPPING,
    )
    assert result == ('from sqlmate.agent.feature import foo as repair; '
                      'from sqlmate.agent import generate\n')
    assert not issues


@pytest.mark.parametrize('text', [
    'import sqlmate.agent.foo\n',
    'from sqlmate.agent.foo import *\n',
    'target = "sqlmate.agent.foo.run"\n',
    'from sqlmate.agent.foo import (\n    run, # keep\n)\n',
])
def test_ambiguous_references_are_reported(text):
    _, issues = rewrite(text, Path('tests/test_foo.py'), Path('tests/test_foo.py'), MAPPING)
    assert issues


def test_relative_import_in_unmoved_consumer():
    result, issues = rewrite(
        'from ..agent.foo import run\n',
        Path('sqlmate/evaluation/runner.py'), Path('sqlmate/evaluation/runner.py'), MAPPING,
    )
    assert result == 'from sqlmate.agent.feature.foo import run\n'
    assert not issues


def test_reject_existing_destination(tmp_path):
    package = tmp_path / 'sqlmate'
    package.mkdir()
    for name in ['foo.py', 'bar.py']:
        (package / name).touch()
    manifest = tmp_path / 'move.json'
    manifest.write_text(json.dumps({'moves': {'sqlmate/foo.py': 'sqlmate/bar.py'}}))
    with pytest.raises(ValueError, match='目标已存在'):
        read_moves(tmp_path, manifest)


def test_preview_then_apply(tmp_path, monkeypatch, capsys):
    from scripts.file_organization import relocate_modules

    package = tmp_path / 'sqlmate'
    package.mkdir()
    (package / '__init__.py').write_text('# existing\n')
    (package / 'foo.py').write_text('VALUE = 42\n')
    (package / 'consumer.py').write_text('from .foo import VALUE\n')
    manifest = tmp_path / 'move.json'
    manifest.write_text(json.dumps({'moves': {'sqlmate/foo.py': 'sqlmate/feature/foo.py'}}))
    monkeypatch.setattr(relocate_modules, 'ROOT', tmp_path)
    monkeypatch.setattr('sys.argv', ['relocate_modules.py', str(manifest)])
    assert relocate_modules.main() == 0
    assert (package / 'foo.py').exists()
    assert not (package / 'feature').exists()
    monkeypatch.setattr('sys.argv', ['relocate_modules.py', str(manifest), '--apply'])
    assert relocate_modules.main() == 0
    assert not (package / 'foo.py').exists()
    assert (package / 'feature/foo.py').read_text() == 'VALUE = 42\n'
    assert (package / 'feature/__init__.py').exists()
    assert (package / '__init__.py').read_text() == '# existing\n'
    assert (package / 'consumer.py').read_text() == 'from sqlmate.feature.foo import VALUE\n'
