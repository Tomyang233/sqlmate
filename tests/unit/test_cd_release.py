"""模拟生产主机上的命令，不读取真实配置或访问 Docker。"""

import os
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.fixture
def host(tmp_path):
    source = Path(__file__).resolve().parents[2] / "deploy"
    (tmp_path / "deploy").mkdir()
    for script in ("release.sh", "rollback.sh"):
        shutil.copy(source / script, tmp_path / "deploy")
    (tmp_path / "settings").write_text("API_IMAGE=api:old\nWEB_IMAGE=web:older\n")
    docker = tmp_path / "docker"
    docker.write_text("""#!/bin/sh
echo "$*" >> calls
case "$*" in
  *' pull '*) exit "${PULL_RESULT:-0}";;
  *' ps -q api') echo api-id;;
  *' ps -q web') echo web-id;;
  inspect*api-id) echo api:old;;
  inspect*web-id) echo web:older;;
esac
""")
    curl = tmp_path / "curl"
    curl.write_text('#!/bin/sh\necho "$*" >> calls\n')
    for command in (docker, curl):
        command.chmod(0o700)

    def run(web=False, rollback=False, pull_result=0):
        script = "rollback.sh" if rollback else "release.sh"
        return subprocess.run(
            ["sh", f"deploy/{script}"], cwd=tmp_path, check=False,
            env={
                "PATH": f"{tmp_path}:{os.defpath}", "DEPLOY_PATH": str(tmp_path),
                "DEPLOY_CONFIG": "settings", "PUBLIC_HOST": "demo.example",
                "RELEASE_REPO": "Owner/Project", "RELEASE_SHA": "abc",
                "RELEASE_WEB": str(web).lower(), "PULL_RESULT": str(pull_result),
            },
        ).returncode

    return run


@pytest.mark.parametrize("web", [False, True])
def test_release_and_rollback_only_published_services(host, tmp_path, web):
    settings = tmp_path / "settings"
    original = settings.read_text()
    assert host(web=web) == 0
    image = "ghcr.io/owner/project/web:sha-abc" if web else "web:older"
    assert settings.read_text() == f"API_IMAGE=ghcr.io/owner/project/api:sha-abc\nWEB_IMAGE={image}\n"
    assert host(rollback=True) == 0
    assert settings.read_text() == original
    calls = (tmp_path / "calls").read_text()
    services = "api web" if web else "api"
    assert f" pull {services}\n" in calls
    assert calls.count(f" up -d --no-deps --no-build --wait {services}\n") == 2
    assert calls.count("https://demo.example/api/health") == 2
    if not web:
        assert "web" not in calls


def test_failed_pull_preserves_settings_and_rollback(host, tmp_path):
    record = tmp_path / ".last-good-tag"
    record.write_text("api:previous\n")
    before = (tmp_path / "settings").read_text()
    assert host(web=True, pull_result=1) != 0
    assert record.read_text() == "api:previous\n"
    assert (tmp_path / "settings").read_text() == before
    assert " up " not in (tmp_path / "calls").read_text()
