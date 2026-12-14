import json
from pathlib import Path

import pytest

from sqlmate.evaluation import cli
from sqlmate.settings import Settings


def _fake_evaluate(captured: dict):
    def fake(
        path,
        limit=None,
        *,
        split=None,
        stage="diag",
        save=None,
        run_dir=None,
        resume=False,
        business_semantics=False,
        clarify=False,
        max_turns=2,
        repair=False,
        max_repairs=2,
        fast=None,
        max_total_tokens=None,
        on_run_created=None,
    ):
        captured.update(
            path=path,
            limit=limit,
            split=split,
            stage=stage,
            save=save,
            run_dir=run_dir,
            resume=resume,
            business_semantics=business_semantics,
            clarify=clarify,
            max_turns=max_turns,
            repair=repair,
            max_repairs=max_repairs,
            fast=fast,
            max_total_tokens=max_total_tokens,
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
        "split": None,
        "stage": "m1",
        "save": True,
        "run_dir": "/tmp/out",
        "resume": False,
        "business_semantics": False,
        "clarify": False,
        "max_turns": 2,
        "repair": False,
        "max_repairs": 2,
        "fast": None,
        "max_total_tokens": None,
    }


def test_cli_forwards_fast(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(cli, "evaluate_file", _fake_evaluate(captured))
    monkeypatch.setattr(cli, "get_settings", lambda: _settings())

    # 带值：--fast 20 → 20
    assert cli.main(["--file", "x.json", "--split", "dev", "--fast", "20"]) == 0
    assert captured["fast"] == 20

    # 不带值：--fast → 默认 40（const）
    assert cli.main(["--file", "x.json", "--split", "dev", "--fast"]) == 0
    assert captured["fast"] == 40

    # 不传：None（全量）
    assert cli.main(["--file", "x.json", "--split", "dev"]) == 0
    assert captured["fast"] is None


def test_cli_forwards_split(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(cli, "evaluate_file", _fake_evaluate(captured))
    monkeypatch.setattr(cli, "get_settings", lambda: _settings())

    assert cli.main(["--file", "x.json", "--split", "dev", "--stage", "m0"]) == 0

    assert captured["split"] == "dev"
    assert captured["stage"] == "m0"


def test_cli_forwards_resume(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(cli, "evaluate_file", _fake_evaluate(captured))
    monkeypatch.setattr(cli, "get_settings", lambda: _settings())

    assert (
        cli.main(
            [
                "--file",
                "x.json",
                "--split",
                "dev",
                "--stage",
                "m0",
                "--run-dir",
                "/tmp/run",
                "--resume",
            ]
        )
        == 0
    )

    assert captured["resume"] is True
    assert captured["run_dir"] == "/tmp/run"


def test_cli_resume_requires_run_dir(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(cli, "evaluate_file", _fake_evaluate(captured))
    monkeypatch.setattr(cli, "get_settings", lambda: _settings())

    with pytest.raises(SystemExit) as excinfo:
        cli.main(["--file", "x.json", "--resume"])

    assert excinfo.value.code == 2
    assert captured == {}


def test_cli_forwards_business_semantics(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(cli, "evaluate_file", _fake_evaluate(captured))
    monkeypatch.setattr(cli, "get_settings", lambda: _settings())

    assert (
        cli.main(
            ["--file", "x.json", "--split", "dev", "--stage", "m1", "--business-semantics"]
        )
        == 0
    )

    assert captured["business_semantics"] is True


def test_cli_forwards_clarify(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(cli, "evaluate_file", _fake_evaluate(captured))
    monkeypatch.setattr(cli, "get_settings", lambda: _settings())

    assert (
        cli.main(
            [
                "--file",
                "x.json",
                "--split",
                "dev",
                "--stage",
                "m2",
                "--business-semantics",
                "--clarify",
            ]
        )
        == 0
    )

    assert captured["clarify"] is True
    assert captured["max_turns"] == 2  # 默认等于 clarify_loop.MAX_TURNS


def test_cli_forwards_max_turns(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(cli, "evaluate_file", _fake_evaluate(captured))
    monkeypatch.setattr(cli, "get_settings", lambda: _settings())

    assert (
        cli.main(
            ["--file", "x.json", "--split", "dev", "--clarify", "--max-turns", "3"]
        )
        == 0
    )

    assert captured["clarify"] is True
    assert captured["max_turns"] == 3


def test_cli_forwards_repair_and_max_repairs(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(cli, "evaluate_file", _fake_evaluate(captured))
    monkeypatch.setattr(cli, "get_settings", lambda: _settings())

    assert (
        cli.main(
            [
                "--file",
                "x.json",
                "--split",
                "dev",
                "--stage",
                "m3",
                "--business-semantics",
                "--repair",
                "--max-repairs",
                "3",
            ]
        )
        == 0
    )

    assert captured["repair"] is True
    assert captured["max_repairs"] == 3


def test_cli_rejects_invalid_max_turns(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(cli, "evaluate_file", _fake_evaluate(captured))
    monkeypatch.setattr(cli, "get_settings", lambda: _settings())

    with pytest.raises(SystemExit) as excinfo:
        cli.main(["--file", "x.json", "--max-turns", "0"])

    assert excinfo.value.code == 2
    assert captured == {}


def test_cli_rejects_invalid_max_repairs(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(cli, "evaluate_file", _fake_evaluate(captured))
    monkeypatch.setattr(cli, "get_settings", lambda: _settings())

    with pytest.raises(SystemExit) as excinfo:
        cli.main(["--file", "x.json", "--max-repairs", "0"])

    assert excinfo.value.code == 2
    assert captured == {}


def test_cli_resume_rejects_no_save(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(cli, "evaluate_file", _fake_evaluate(captured))
    monkeypatch.setattr(cli, "get_settings", lambda: _settings())

    with pytest.raises(SystemExit) as excinfo:
        cli.main(
            ["--file", "x.json", "--run-dir", "/tmp/run", "--resume", "--no-save"]
        )

    assert excinfo.value.code == 2
    assert captured == {}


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


def test_slice_summary_displays_table_and_ambiguity_buckets(capsys):
    cli._print_slice_summary({
        "total": 3, "ex_rate": 1 / 3,
        "by_table_count": {"2": {"total": 3, "ex_rate": 1 / 3, "noise_band_pp": 100.0}},
        "by_ambiguity": {"sales_amount": {"total": 3, "ex_rate": 1 / 3, "noise_band_pp": 100.0}},
    })
    output = capsys.readouterr().out
    assert "## 单表/多表" in output
    assert "| 2 | 3 | 33.33% | 100.00pp |" in output
    assert "## 按歧义槽位" in output
    assert "| sales_amount | 3 | 33.33% | 100.00pp |" in output


def test_empty_slice_summary_does_not_invent_sample_count(capsys):
    cli._print_slice_summary({})
    assert "共 0 条，总体 EX —" in capsys.readouterr().out


def test_cli_forwards_max_total_tokens(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(cli, "evaluate_file", _fake_evaluate(captured))
    monkeypatch.setattr(cli, "get_settings", lambda: _settings())

    assert cli.main(["--file", "x.json", "--max-total-tokens", "500000"]) == 0
    assert captured["max_total_tokens"] == 500000


def test_cli_rejects_invalid_max_total_tokens(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(cli, "evaluate_file", _fake_evaluate(captured))
    monkeypatch.setattr(cli, "get_settings", lambda: _settings())

    with pytest.raises(SystemExit) as excinfo:
        cli.main(["--file", "x.json", "--max-total-tokens", "0"])

    assert excinfo.value.code == 2
    assert captured == {}


def test_cli_returns_2_when_token_budget_exceeded(monkeypatch, capsys):
    def boom(*args, **kwargs):
        created = kwargs.get("on_run_created")
        if created is not None:
            created(Path("/tmp/fake-run"))
        raise cli.TokenBudgetExceeded(120, 100)

    monkeypatch.setattr(cli, "evaluate_file", boom)
    monkeypatch.setattr(cli, "get_settings", lambda: _settings())

    assert cli.main(["--file", "x.json"]) == 2
    err = capsys.readouterr().err
    assert "已用 120" in err
    assert "artifacts: /tmp/fake-run" in err
