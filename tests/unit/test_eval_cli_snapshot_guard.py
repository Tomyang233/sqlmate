"""评测入口的快照闸门（阶段 7.1）：演示裁剪库不得产出 EX 结论。"""

from __future__ import annotations

import pytest

from sqlmate.evaluation import cli as cli_module
from sqlmate.execution.snapshot import SnapshotInfo, SnapshotProbeError


def test_demo_snapshot_is_rejected(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setattr(
        cli_module,
        "probe_snapshot",
        lambda dsn: SnapshotInfo(demo=True, snapshot_id="demo-2018"),
    )
    called: list[object] = []
    monkeypatch.setattr(cli_module, "evaluate_file", lambda *a, **k: called.append(a))

    with pytest.raises(SystemExit) as exc:
        cli_module.main(["--file", "data/eval/smoke.json"])

    assert exc.value.code == 2
    assert called == []
    assert "演示裁剪快照" in capsys.readouterr().err


def test_full_snapshot_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_module, "probe_snapshot", lambda dsn: SnapshotInfo(demo=False))
    called: list[object] = []

    def fake_evaluate(*args, **kwargs):
        called.append(args)
        return []

    monkeypatch.setattr(cli_module, "evaluate_file", fake_evaluate)
    monkeypatch.setattr(cli_module, "summarize", lambda results: {})

    assert cli_module.main(["--file", "data/eval/smoke.json", "--no-save"]) == 0
    assert called, "全量快照应继续执行评测"


def test_probe_failure_warns_but_continues(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    def boom(dsn: str):
        raise SnapshotProbeError("db down")

    monkeypatch.setattr(cli_module, "probe_snapshot", boom)
    called: list[object] = []

    def fake_evaluate(*args, **kwargs):
        called.append(args)
        return []

    monkeypatch.setattr(cli_module, "evaluate_file", fake_evaluate)
    monkeypatch.setattr(cli_module, "summarize", lambda results: {})

    assert cli_module.main(["--file", "data/eval/smoke.json", "--no-save"]) == 0
    assert called
    assert "无法确认数据库快照" in capsys.readouterr().err
