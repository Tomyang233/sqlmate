"""测试入口的「跳过 .env」开关：默认读 .env，置位后只认环境变量与默认值。"""

import os
from pathlib import Path

from sqlmate import settings


def _env_file_with_marker(tmp_path: Path) -> Path:
    path = tmp_path / "sample.env"
    path.write_text("LLM_FAST_MODEL=from-dotenv\n", encoding="utf-8")
    return path


def test_settings_reads_env_file_by_default(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ENV_FILE", _env_file_with_marker(tmp_path))
    monkeypatch.delenv(settings.SKIP_DOTENV_ENV, raising=False)
    monkeypatch.delenv("LLM_FAST_MODEL", raising=False)

    assert settings.Settings().llm_fast_model == "from-dotenv"


def test_skip_dotenv_uses_env_and_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ENV_FILE", _env_file_with_marker(tmp_path))
    monkeypatch.setenv(settings.SKIP_DOTENV_ENV, "1")
    monkeypatch.setenv("LLM_FAST_MODEL", "from-env")

    # 显式注入的环境变量仍生效
    assert settings.Settings().llm_fast_model == "from-env"

    # 未注入的配置回落到默认值，不读 .env
    monkeypatch.delenv("LLM_FAST_MODEL")
    monkeypatch.delenv("SQLMATE_DSN", raising=False)
    loaded = settings.Settings()
    assert loaded.llm_fast_model is None
    assert loaded.sqlmate_dsn.startswith("postgresql://olist_ro:CHANGE_ME_OLIST_RO_PW@")


def test_load_env_files_injects_without_overriding_process_env(tmp_path, monkeypatch):
    path = tmp_path / "local.env"
    path.write_text("LLM_FAST_MODEL=from-file\n", encoding="utf-8")
    monkeypatch.delenv("LLM_FAST_MODEL", raising=False)

    settings.load_env_files([path])
    assert os.environ["LLM_FAST_MODEL"] == "from-file"

    monkeypatch.setenv("LLM_FAST_MODEL", "from-process")
    settings.load_env_files([path])
    assert os.environ["LLM_FAST_MODEL"] == "from-process"


def test_planning_is_disabled_by_default(monkeypatch):
    monkeypatch.setenv(settings.SKIP_DOTENV_ENV, "1")
    monkeypatch.delenv("PLANNING_ENABLED", raising=False)

    assert settings.Settings().planning_enabled is False
