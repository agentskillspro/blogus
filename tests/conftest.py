import os
import shutil
import subprocess
from pathlib import Path

import pytest

FIXTURE = Path(__file__).parent / "fixtures" / "project"


def git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    out = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, env=env, check=True
    )
    return out.stdout


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch, tmp_path_factory):
    """No test may read the developer's real credentials, config or keys."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("ASP_CONFIG_DIR", str(home / "asp"))
    for var in (
        "ASP_API_KEY",
        "ASP_API_URL",
        "BLOGUS_MODEL",
        "BLOGUS_JUDGE_MODEL",
        "CI",
        "BLOGUS_NO_INPUT",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GITHUB_STEP_SUMMARY",
    ):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def project(tmp_path) -> Path:
    """A copy of tests/fixtures/project (not a git repo)."""
    dest = tmp_path / "project"
    shutil.copytree(FIXTURE, dest)
    return dest


@pytest.fixture
def git_project(project) -> Path:
    """The fixture project as a git repo with one commit; node_modules ignored."""
    (project / ".gitignore").write_text("node_modules/\n")
    git(project, "init", "-q", "-b", "main")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "init")
    return project
