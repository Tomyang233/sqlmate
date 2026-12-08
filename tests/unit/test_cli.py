import json
from pathlib import Path

from sqlmate.evaluation import cli
from sqlmate.settings import Settings


def _fake_evaluate(captured: dict):
    def fake(
        path,
        limit=None,
        *,
        stage="diag",
        save=None,
        run_dir=None,
        on_run_created=None,
    ):
        captured.update(
            path=path, limit=limit, stage=stage, save=save, run_dir=run_dir
        )
        if save and on_run_created is not None:
            on_run_created(Path("/tmp/fake-run"))
        return []

    return fake


def _settings(**overrides) -> Settings:
    values = {"_env_file": None, "save_artifacts": True}
    values.update(overrides)
    return Settings(**values)


def test_cli_forwards_arguments(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(cli, "evaluate_file", _fake_evaluate(captured))
    monkeypatch.setattr(cli, "get_settings", lambda: _settings())

    code = cli.main(
        ["--file", "x.json", "--limit", "3", "--stage", "m1", "--run-dir", "/tmp/out"]
    )

    assert code == 0
    assert captured == {
        "path": "x.json",
        "limit": 3,
        "stage": "m1",
        "save": True,
        "run_dir": "/tmp/out",
    }


def test_cli_default_stage_is_diag(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(cli, "evaluate_file", _fake_evaluate(captured))
    monkeypatch.setattr(cli, "get_settings", lambda: _settings())

    assert cli.main(["--file", "x.json"]) == 0
    assert captured["stage"] == "diag"


def test_cli_no_save_overrides_settings(monkeypatch, capsys):
    captured: dict = {}
    monkeypatch.setattr(cli, "evaluate_file", _fake_evaluate(captured))
    monkeypatch.setattr(cli, "get_settings", lambda: _settings())

    assert cli.main(["--file", "x.json", "--no-save"]) == 0

    assert captured["save"] is False
    assert "artifacts:" not in capsys.readouterr().out


def test_cli_respects_settings_save_flag(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(cli, "evaluate_file", _fake_evaluate(captured))
    monkeypatch.setattr(
        cli, "get_settings", lambda: _settings(save_artifacts=False)
    )

    cli.main(["--file", "x.json"])

    assert captured["save"] is False


def test_cli_json_keeps_stdout_pure(monkeypatch, capsys):
    captured: dict = {}
    monkeypatch.setattr(cli, "evaluate_file", _fake_evaluate(captured))
    monkeypatch.setattr(cli, "get_settings", lambda: _settings())

    assert cli.main(["--file", "x.json", "--json"]) == 0

    output = capsys.readouterr()
    assert json.loads(output.out) == {"total": 0}
    assert "artifacts: /tmp/fake-run" in output.err
