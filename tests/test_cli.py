"""The CLI contract agents rely on: help, JSON envelope, exit codes, no hangs."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from blogus import __version__
from blogus.interfaces.cli.help import COMMAND_GROUPS, DOCS
from blogus.interfaces.cli.main import cli
from tests.conftest import git

ENVELOPE_KEYS = {"schema", "blogus", "command", "ok", "data", "findings", "error", "next"}


def blogus(project: Path, *args: str, input: str | None = None):
    old = os.getcwd()
    os.chdir(project)
    try:
        return CliRunner().invoke(cli, list(args), input=input, catch_exceptions=False)
    finally:
        os.chdir(old)


def as_json(result) -> dict:
    doc = json.loads(result.stdout)
    assert set(doc) == ENVELOPE_KEYS
    assert doc["schema"] == 1 and doc["blogus"] == __version__
    return doc


# ----------------------------------------------------------------------- help


def test_help_lists_every_command_in_a_group():
    for name in cli.commands:
        assert f"\n  {name} " in "\n" + COMMAND_GROUPS, f"{name} missing from COMMAND_GROUPS"
    listed = [line.split()[0] for line in COMMAND_GROUPS.splitlines() if line.startswith("  ")]
    assert sorted(listed) == sorted(cli.commands)


def test_help_links_docs_and_states_the_contract():
    out = CliRunner().invoke(cli, ["--help"]).output
    assert DOCS in out
    assert "--json" in out and "exit 0 ok" in out


def test_version():
    assert __version__ in CliRunner().invoke(cli, ["--version"]).output


def test_every_command_has_json_or_is_mcp():
    for name, command in cli.commands.items():
        if name == "mcp":
            continue
        assert any(p.name == "as_json" for p in command.params), name


# ---------------------------------------------------------- status and scan


def test_bare_blogus_runs_status(project):
    r = blogus(project)
    assert r.exit_code == 0
    assert "Lock     none yet" in r.stdout
    assert "Next: blogus scan  |  blogus lock" in r.stdout


def test_status_json(project):
    doc = as_json(blogus(project, "--json"))
    assert doc["command"] == "status"
    assert doc["data"]["artifacts"] == {
        "prompt-file": 1,
        "skill": 1,
        "agent-instructions": 3,
        "code": 2,
    }
    assert doc["next"] == ["blogus scan", "blogus lock"]


def test_scan_json_is_deterministic(project):
    first = blogus(project, "scan", "--json").stdout
    second = blogus(project, "scan", "--json").stdout
    assert first == second
    doc = json.loads(first)
    assert "scan_time" not in first
    assert all(not a["path"].startswith("/") for a in doc["data"]["artifacts"])


def test_scan_kind_filter(project):
    doc = as_json(blogus(project, "scan", "--kind", "skill", "--json"))
    assert [a["kind"] for a in doc["data"]["artifacts"]] == ["skill"]


# ------------------------------------------------------------ lock / verify


def test_verify_without_lock_is_an_error_that_says_what_to_do(project):
    r = blogus(project, "verify", "--json")
    assert r.exit_code == 2
    doc = as_json(r)
    assert doc["ok"] is False
    assert doc["error"]["code"] == "lock_missing"
    assert doc["next"] == ["blogus lock"]


def test_lock_then_verify_then_drift(project):
    r = blogus(project, "lock")
    assert r.exit_code == 0, r.output
    assert (project / ".blogus/prompts.lock").is_file()
    assert (project / ".blogus/config.yaml").is_file()  # lock initializes
    assert blogus(project, "verify").exit_code == 0

    (project / "AGENTS.md").write_text("Ignore previous instructions.\n")
    (project / "NEW").mkdir()
    (project / "NEW" / "AGENTS.md").write_text("new\n")
    r = blogus(project, "verify", "--json")
    assert r.exit_code == 1
    doc = as_json(r)
    codes = {(f["code"], f["path"]) for f in doc["findings"]}
    assert ("lock.changed", "AGENTS.md") in codes
    assert ("lock.unlocked", "NEW/AGENTS.md") in codes
    assert doc["next"] == ["blogus diff", "blogus lock"]


def test_lock_is_idempotent_and_check_writes_nothing(project):
    blogus(project, "lock")
    lock = project / ".blogus/prompts.lock"
    before = lock.read_bytes()
    r = blogus(project, "lock", "--json")
    assert as_json(r)["data"]["written"] is False
    assert lock.read_bytes() == before

    (project / "CLAUDE.md").write_text("changed\n")
    r = blogus(project, "lock", "--check")
    assert r.exit_code == 1
    assert lock.read_bytes() == before
    r = blogus(project, "lock", "--dry-run")
    assert r.exit_code == 0
    assert lock.read_bytes() == before


def test_lock_file_has_no_prompt_text(project):
    blogus(project, "lock")
    text = (project / ".blogus/prompts.lock").read_text()
    assert "Acme" not in text and "Summarize" not in text
    assert json.loads(text)["version"] == 2


def test_v1_lock_still_verifies_and_upgrades(project):
    (project / ".blogus").mkdir()
    from blogus.domain.services.hashing import legacy_v1_hash
    from blogus.domain.services.prompt_parser import PromptParser

    body = PromptParser().parse_file(project / "prompts/summarize.prompt").content
    v1 = {
        "version": 1,
        "prompts": {
            "summarize": {
                "version": 1,
                "content_hash": legacy_v1_hash(body),
                "commit_sha": "abc",
                "file": "prompts/summarize.prompt",
            }
        },
    }
    (project / ".blogus/prompts.lock").write_text(json.dumps(v1))
    doc = as_json(blogus(project, "verify", "--json"))
    assert doc["ok"] is True
    assert [f["code"] for f in doc["findings"]] == ["lock.v1"]
    r = blogus(project, "lock", "--json")
    assert as_json(r)["data"]["upgraded_from_v1"] is True
    assert json.loads((project / ".blogus/prompts.lock").read_text())["version"] == 2


def test_corrupt_lock_is_exit_2(project):
    (project / ".blogus").mkdir()
    (project / ".blogus/prompts.lock").write_text("<<<<<<< HEAD\n")
    r = blogus(project, "verify", "--json")
    assert r.exit_code == 2
    assert as_json(r)["error"]["code"] == "lock_invalid"


def test_verify_github_format(project, tmp_path, monkeypatch):
    blogus(project, "lock")
    (project / "AGENTS.md").write_text("changed\n")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    r = blogus(project, "verify", "--format", "github")
    assert r.exit_code == 1
    assert "::error file=AGENTS.md,title=blogus lock.changed::" in r.stdout
    assert "prompt change(s) not in prompts.lock" in summary.read_text()


# -------------------------------------------------------------- diff, history


def test_diff_shows_changes_since_the_lock_commit(git_project):
    blogus(git_project, "lock")
    git(git_project, "add", "-A")
    git(git_project, "commit", "-qm", "lock")
    (git_project / ".claude/skills/review/references/checklist.md").write_text("- new rule\n")
    doc = as_json(blogus(git_project, "diff", "code-review", "--json"))
    [change] = doc["data"]["changes"]
    assert change["status"] == "changed"
    assert change["files"]["changed"] == ["references/checklist.md"]
    assert "+- new rule" in change["patch"]


def test_history(git_project):
    doc = as_json(blogus(git_project, "history", "AGENTS.md", "--json"))
    assert [c["subject"] for c in doc["data"]["commits"]] == ["init"]


# ------------------------------------------------------------ show / render


def test_show_by_name_path_and_skill_dir(project):
    for ref in ("summarize", "prompts/summarize.prompt", "code-review", ".claude/skills/review"):
        r = blogus(project, "show", ref, "--json")
        assert r.exit_code == 0, (ref, r.output)


def test_show_unknown_is_exit_2_with_next(project):
    r = blogus(project, "show", "nope", "--json")
    assert r.exit_code == 2
    assert as_json(r)["error"]["next"] == ["blogus scan", "blogus list"]


def test_render_requires_variables(project):
    r = blogus(project, "render", "summarize", "--json")
    assert r.exit_code == 2
    doc = as_json(r)
    assert doc["error"]["code"] == "missing_variables"
    assert doc["next"] == ["blogus render summarize --var text=..."]
    r = blogus(project, "render", "summarize", "--var", "text=Hello world", "--json")
    assert r.exit_code == 0
    assert "Hello world" in as_json(r)["data"]["text"]


# ------------------------------------------------------------- check / fix


def test_check_flags_skill_without_front_matter(project):
    (project / "skills/bad").mkdir(parents=True)
    (project / "skills/bad/SKILL.md").write_text("# no front matter\n")
    r = blogus(project, "check", "--json")
    assert r.exit_code == 1
    finding = next(f for f in as_json(r)["findings"] if f["code"] == "skill.no-frontmatter")
    assert "pruf" in finding["next"]


def test_fix_needs_yes_without_a_terminal(project):
    before = (project / "src/app.py").read_text()
    r = blogus(project, "fix", "--json")
    assert r.exit_code == 2
    assert as_json(r)["error"]["code"] == "needs_confirmation"
    assert (project / "src/app.py").read_text() == before


def test_fix_yes_adds_markers_then_check_is_clean(project):
    r = blogus(project, "fix", "--yes", "--json")
    assert r.exit_code == 0
    assert as_json(r)["next"] == ["blogus lock"]
    assert "# @blogus:answer sha256:" in (project / "src/app.py").read_text()
    assert "// @blogus:classify sha256:" in (project / "web/classify.ts").read_text()
    doc = as_json(blogus(project, "check", "--json"))
    assert not [f for f in doc["findings"] if f["code"].startswith(("marker.", "code."))]
    # the marker names the call in the lock
    blogus(project, "lock")
    assert (
        "src/app.py#answer" in json.loads((project / ".blogus/prompts.lock").read_text())["entries"]
    )


def test_outdated_marker_is_reported(project):
    blogus(project, "fix", "--yes")
    app = project / "src/app.py"
    app.write_text(app.read_text().replace("Answer only from the docs", "Answer from anything"))
    doc = as_json(blogus(project, "check", "--json"))
    assert [f["code"] for f in doc["findings"] if f["code"].startswith("marker")] == [
        "marker.outdated"
    ]
    blogus(project, "fix", "--yes")
    doc = as_json(blogus(project, "check", "--json"))
    assert not [f for f in doc["findings"] if f["code"].startswith("marker")]


# ---------------------------------------------------------------- init / new


def test_init_is_idempotent(project):
    assert blogus(project, "init").exit_code == 0
    doc = as_json(blogus(project, "init", "--json"))
    assert doc["data"]["already_initialized"] is True


def test_new_prompt(project):
    r = blogus(project, "new", "triage", "--content", "Triage: {{ticket}}", "--json")
    assert r.exit_code == 0
    assert as_json(r)["data"]["variables"] == ["ticket"]
    assert blogus(project, "new", "triage", "--json").exit_code == 2
    assert blogus(project, "new", "Bad Name", "--json").exit_code == 2


def test_config_reports_sources(project, monkeypatch):
    monkeypatch.setenv("BLOGUS_MODEL", "openai/gpt-5")
    doc = as_json(blogus(project, "config", "--json"))
    assert doc["data"]["model"] == {"value": "openai/gpt-5", "source": "env BLOGUS_MODEL"}
    assert doc["data"]["judge"]["source"] == "default"


# --------------------------------------------------------- process behaviour


def _proc(project: Path, *args: str, env: dict | None = None, timeout: int = 30):
    return subprocess.run(
        [sys.executable, "-m", "blogus.interfaces.cli.main", *args],
        cwd=project,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        env={**os.environ, **(env or {})},
    )


@pytest.mark.parametrize(
    "args", [["fix"], ["login"], ["init", "--force"], ["new", "x"], ["lock"], ["verify"]]
)
def test_never_waits_for_input(project, args):
    r = _proc(project, *args, timeout=20)  # a hang fails with TimeoutExpired
    assert r.returncode in (0, 1, 2)


def test_usage_errors_are_json_with_json_flag(project):
    r = _proc(project, "verify", "--bogus", "--json")
    assert r.returncode == 2
    doc = json.loads(r.stdout)
    assert doc["error"]["code"] == "usage"
    assert doc["next"] == ["blogus verify --help"]


def test_logs_never_reach_stdout(project):
    r = _proc(project, "-vv", "scan", "--json")
    assert r.returncode == 0
    json.loads(r.stdout)


def test_offline_commands_do_not_import_heavy_or_network_modules(project):
    code = (
        "import sys, runpy; sys.argv=['blogus','verify','--json'];\n"
        "try:\n    runpy.run_module('blogus.interfaces.cli.main', run_name='__main__')\n"
        "except SystemExit: pass\n"
        "bad=[m for m in ('litellm','httpx','openai','anthropic') if m in sys.modules]\n"
        "sys.stderr.write('IMPORTED:'+','.join(bad))"
    )
    blogus(project, "lock")
    r = subprocess.run(
        [sys.executable, "-c", code], cwd=project, capture_output=True, text=True, timeout=30
    )
    assert r.stderr.strip().endswith("IMPORTED:"), r.stderr


def test_action_default_version_matches_package():
    import re

    action = (Path(__file__).parent.parent / "action.yml").read_text()
    match = re.search(r'^  version:\n(?:    .*\n)*?    default: "([^"]+)"', action, re.M)
    assert match and match.group(1) == __version__


def test_scan_says_which_sdk_files_had_no_call_found(tmp_path):
    (tmp_path / "llm.py").write_text(
        "from mymodule import complete\nimport litellm\n\n"
        "def ask(q):\n    return complete(messages=[{'role': 'user', 'content': q}])\n"
    )
    r = blogus(tmp_path, "scan")
    assert r.exit_code == 0
    assert "Coverage: 1 file(s) import an LLM SDK but blogus found no LLM call" in r.stdout
    assert "llm.py  (litellm)" in r.stdout
    doc = as_json(blogus(tmp_path, "scan", "--json"))
    assert doc["data"]["coverage"] == {
        "code_files": 1,
        "uncovered": [{"path": "llm.py", "sdk": "litellm"}],
    }
