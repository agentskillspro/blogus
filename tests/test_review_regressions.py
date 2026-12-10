"""Regression tests for the issues found in the Codex review of 0.4.0."""

import io
import json
import os
import sys
import types
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner

from blogus.application import account_ops
from blogus.application import operations as ops
from blogus.domain.services import hashing
from blogus.domain.services.detection_engine import scan
from blogus.infrastructure.asp.client import AspClient
from blogus.infrastructure.parsers.js_parser import JSPromptParser
from blogus.infrastructure.parsers.python_parser import PythonPromptParser
from blogus.interfaces.cli.main import cli
from blogus.interfaces.mcp.server import Server, serve
from blogus.shared.exceptions import ApiError, InvalidInput
from tests.conftest import git


def blogus(project: Path, *args: str, input: str | None = None):
    old = os.getcwd()
    os.chdir(project)
    try:
        return CliRunner().invoke(cli, list(args), input=input, catch_exceptions=False)
    finally:
        os.chdir(old)


def code_hash(source: str, parser=PythonPromptParser) -> list[str]:
    return [
        hashing.hash_text(d.hash_input)
        for d in parser().parse_string(source)
        if d.detection_type == "llm_call"
    ]


# 1. push can't carry prompt text: unknown lock fields are refused


def test_lock_with_unknown_fields_is_invalid(project):
    blogus(project, "lock")
    lock_path = project / ".blogus/prompts.lock"
    data = json.loads(lock_path.read_text())
    data["entries"]["AGENTS.md"]["prompt_text"] = "PRIVATE PROMPT CANARY"
    lock_path.write_text(json.dumps(data))
    r = blogus(project, "verify", "--json")
    assert r.exit_code == 2
    assert json.loads(r.stdout)["error"]["code"] == "lock_invalid"


# 2. tree hash encoding can't collide


def test_tree_hash_rejects_ambiguous_paths():
    with pytest.raises(ValueError):
        hashing.tree_hash({"a\n" + "0" * 64 + "  b": "1" * 64})


@pytest.mark.skipif(sys.platform == "win32", reason="newlines in file names are POSIX only")
def test_files_with_newlines_are_skipped_and_reported(tmp_path):
    (tmp_path / "skill").mkdir()
    (tmp_path / "skill" / "SKILL.md").write_text("---\nname: s\ndescription: d\n---\n")
    (tmp_path / "skill" / "evil\nname.md").write_text("x")
    result = scan(tmp_path)
    [skill] = result.by_kind("skill")
    assert list(skill.files) == ["SKILL.md"]
    assert any("newline" in p.message for p in result.problems)


# 3. python names resolve by scope and position


def test_python_names_resolve_per_function():
    src = """
import openai
def first():
    system = "FIRST"
    return openai.chat.completions.create(messages=[{"role": "system", "content": system}])
def second():
    system = "SECOND"
    return openai.chat.completions.create(messages=[{"role": "system", "content": system}])
"""
    before = code_hash(src)
    after = code_hash(src.replace("FIRST", "CHANGED"))
    assert before[0] != after[0] and before[1] == after[1]


def test_python_name_uses_the_assignment_before_the_call():
    src = """
import openai
def f():
    s = "ONE"
    openai.chat.completions.create(messages=[{"role": "user", "content": s}])
    s = "TWO"
    openai.chat.completions.create(messages=[{"role": "user", "content": s}])
"""
    first, second = PythonPromptParser().parse_string(src)
    assert "ONE" in first.prompt_text and "TWO" in second.prompt_text


# 4. structured inputs are part of the hash


def test_responses_input_list_and_content_blocks_are_hashed():
    src = """
import openai
openai.responses.create(model="m", input=[{"role": "user", "content": "OLD"}])
openai.chat.completions.create(messages=[{"role": "user", "content": [{"type": "text", "text": "OLD"}]}])
"""
    before = code_hash(src)
    assert len(before) == 2
    after = code_hash(src.replace("OLD", "NEW"))
    assert before[0] != after[0] and before[1] != after[1]


# 5. JS: the system prompt and every message count


def test_js_system_prompt_counts():
    src = (
        'client.messages.create({ system: "OLD", messages: [{ role: "user", content: "Hello" }] });'
    )
    assert code_hash(src, JSPromptParser) != code_hash(src.replace("OLD", "NEW"), JSPromptParser)


def test_js_calls_in_comments_are_ignored_and_in_strings_are_uncertain():
    assert JSPromptParser().parse_string("// client.messages.create({})\n") == []
    [d] = JSPromptParser().parse_string('const doc = "openai.chat.completions.create(";\n')
    assert d.incomplete and not d.markable  # hashed as a whole file, never marked


def test_js_whitespace_and_comments_do_not_change_the_hash():
    a = 'client.messages.create({ system: "S", messages: [] });'
    b = 'client.messages.create({\n  // why\n  system:   "S",\n  messages: []\n});'
    assert code_hash(a, JSPromptParser) == code_hash(b, JSPromptParser) != []


# 6. message boundaries are kept


def test_message_boundaries_change_the_hash():
    one = 'import openai\nopenai.chat.completions.create(messages=[{"role": "user", "content": "a\\n[user] b"}])\n'
    two = (
        "import openai\nopenai.chat.completions.create(messages=["
        '{"role": "user", "content": "a"}, {"role": "user", "content": "b"}])\n'
    )
    assert code_hash(one) != code_hash(two)


# 7. ids never collide


def test_marker_names_never_collide(tmp_path):
    (tmp_path / "x.py").write_text(
        "import openai\n"
        "# @blogus:same\n"
        "openai.chat.completions.create(messages=[{'role': 'user', 'content': 'a'}])\n"
        "# @blogus:same-2\n"
        "openai.chat.completions.create(messages=[{'role': 'user', 'content': 'b'}])\n"
        "# @blogus:same\n"
        "openai.chat.completions.create(messages=[{'role': 'user', 'content': 'c'}])\n"
    )
    ids = [a.id for a in scan(tmp_path, ("code",)).artifacts]
    assert len(ids) == len(set(ids)) == 3


# 8. cloud verify checks the files first


def test_cloud_verify_fails_on_local_drift_without_network(git_project, monkeypatch):
    ops.lock(ops.project(git_project))
    (git_project / "AGENTS.md").write_text("edited\n")
    monkeypatch.setattr(
        account_ops, "AspClient", lambda *a, **k: pytest.fail("no network expected")
    )
    r = account_ops.verify_cloud(ops.project(git_project))
    assert r.exit_code == 1
    assert r.findings[0].code == "cloud.local-drift"


# 9. a root-level skill doesn't hash blogus's own files


def test_root_skill_lock_is_stable(tmp_path):
    (tmp_path / "SKILL.md").write_text(
        "---\nname: root\ndescription: A skill at the repo root.\n---\n"
    )
    (tmp_path / "ref.md").write_text("x\n")
    assert blogus(tmp_path, "lock").exit_code == 0
    assert blogus(tmp_path, "verify").exit_code == 0
    assert blogus(tmp_path, "lock", "--check").exit_code == 0


# 10/11. fix inserts at statement boundaries; markers belong to one call


def test_fix_keeps_python_valid_with_line_continuations(tmp_path):
    src = "import openai\nanswer = \\\n    openai.responses.create(input='Hello')\n"
    (tmp_path / "a.py").write_text(src)
    assert blogus(tmp_path, "fix", "--yes").exit_code == 0
    fixed = (tmp_path / "a.py").read_text()
    compile(fixed, "a.py", "exec")
    assert fixed.splitlines()[1].startswith("# @blogus:")


def test_marker_belongs_to_one_call(tmp_path):
    (tmp_path / "a.py").write_text(
        "import openai\n"
        "# @blogus:first sha256:0000000000000000\n"
        "openai.chat.completions.create(messages=[{'role': 'user', 'content': 'a'}])\n"
        "openai.chat.completions.create(messages=[{'role': 'user', 'content': 'b'}])\n"
    )
    arts = sorted(scan(tmp_path, ("code",)).artifacts, key=lambda a: a.line)
    assert [a.marker.name if a.marker else None for a in arts] == ["first", None]


# 12. marker updates keep CRLF and handle uppercase hashes


def test_marker_update_keeps_crlf_and_replaces_uppercase(tmp_path):
    body = (
        "import openai\r\n# @blogus:greet sha256:ABCDEF0123456789\r\n"
        "openai.chat.completions.create(messages=[{'role': 'user', 'content': 'hi'}])\r\n"
    )
    (tmp_path / "a.py").write_bytes(body.encode())
    assert blogus(tmp_path, "fix", "--yes").exit_code == 0
    raw = (tmp_path / "a.py").read_bytes()
    assert raw.count(b"\r\n") == 3 and b"ABCDEF" not in raw and raw.count(b"sha256:") == 1


# 13. --json always means one JSON document


def test_json_beats_format_github(project):
    blogus(project, "lock")
    r = blogus(project, "verify", "--format", "github", "--json")
    assert json.loads(r.stdout)["command"] == "verify"


def test_json_version():
    import subprocess

    r = subprocess.run(
        [sys.executable, "-m", "blogus.interfaces.cli.main", "--json", "--version"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert json.loads(r.stdout)["data"]["version"]


# 14. '-' never waits on a terminal


def test_stdin_dash_refuses_a_terminal(monkeypatch):
    from blogus.interfaces.cli.output import read_stdin

    monkeypatch.setattr(
        sys, "stdin", types.SimpleNamespace(isatty=lambda: True, read=lambda: pytest.fail())
    )
    with pytest.raises(InvalidInput):
        read_stdin("--content")


# 15/16. MCP validates arguments and survives bad requests


def test_mcp_dry_run_null_does_not_write(project):
    server = Server(project)
    reply = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "blogus_lock", "arguments": {"dry_run": None}},
        }
    )
    assert reply["error"]["code"] == -32602
    assert not (project / ".blogus/prompts.lock").exists()


def test_mcp_survives_malformed_requests(project):
    stdout = io.StringIO()
    lines = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": 7},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": ["x"]}},
        {"jsonrpc": "2.0", "id": 3, "method": "ping"},
    ]
    serve(project, stdin=io.StringIO("".join(json.dumps(m) + "\n" for m in lines)), stdout=stdout)
    replies = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert [r["id"] for r in replies] == [1, 2, 3]
    assert "error" in replies[0] and "error" in replies[1] and replies[2]["result"] == {}


# 17. compare failures show in the exit code


def test_compare_all_failed_is_an_error(project, monkeypatch):
    async def acompletion(**kwargs):
        raise RuntimeError("boom")

    monkeypatch.setitem(
        sys.modules,
        "litellm",
        types.SimpleNamespace(
            acompletion=acompletion, validate_environment=lambda m: {"keys_in_environment": True}
        ),
    )
    r = blogus(
        project, "compare", "summarize", "-m", "a/b", "-m", "c/d", "--var", "text=x", "--json"
    )
    assert r.exit_code == 2


# 18. v1 locks from Windows, and the exact 0.3 body rule


def test_v1_windows_paths_and_bom(project):
    (project / ".blogus").mkdir()
    text = (project / "prompts/summarize.prompt").read_text()
    from blogus.domain.services.lockfile import legacy_v1_body

    lock = {
        "version": 1,
        "prompts": {
            "summarize": {
                "version": 1,
                "commit_sha": "x",
                "content_hash": hashing.legacy_v1_hash(legacy_v1_body(text)),
                "file": "prompts\\summarize.prompt",
            }
        },
    }
    (project / ".blogus/prompts.lock").write_text(json.dumps(lock))
    assert json.loads(blogus(project, "verify", "--json").stdout)["ok"] is True


# 19. a typo'd kind can't hide drift


def test_unknown_kind_is_lock_invalid(project):
    blogus(project, "lock")
    path = project / ".blogus/prompts.lock"
    data = json.loads(path.read_text())
    data["entries"]["AGENTS.md"]["kind"] = "typo"
    path.write_text(json.dumps(data))
    assert blogus(project, "verify").exit_code == 2


# 20. root discovery stays inside the current repository


def test_nested_repo_does_not_use_outer_project(tmp_path):
    outer = tmp_path / "outer"
    inner = outer / "vendor" / "inner"
    inner.mkdir(parents=True)
    git(outer, "init", "-q")
    (outer / ".blogus").mkdir()
    git(inner, "init", "-q")
    from blogus.config import find_root

    assert find_root(inner) == inner.resolve()


def test_explicit_path_is_the_root(project):
    sub = project / "src"
    doc = json.loads(blogus(project, "status", "--path", str(sub), "--json").stdout)
    assert doc["data"]["root"] == str(sub.resolve())
    r = blogus(project, "status", "--path", str(project / "missing"), "--json")
    assert r.exit_code == 2


# 22. diff compares with the committed lock


def test_diff_after_uncommitted_relock(git_project):
    blogus(git_project, "lock")
    git(git_project, "add", "-A")
    git(git_project, "commit", "-qm", "lock")
    (git_project / "AGENTS.md").write_text("changed\n")
    blogus(git_project, "lock")  # re-locked, not committed
    doc = json.loads(blogus(git_project, "diff", "--json").stdout)
    assert [c["id"] for c in doc["data"]["changes"]] == ["AGENTS.md"]
    assert "+changed" in doc["data"]["changes"][0]["patch"]


def test_diff_shows_new_untracked_file_content(git_project):
    blogus(git_project, "lock")
    git(git_project, "add", "-A")
    git(git_project, "commit", "-qm", "lock")
    (git_project / "GEMINI.md").write_text("brand new rules\n")
    doc = json.loads(blogus(git_project, "diff", "--json").stdout)
    [change] = doc["data"]["changes"]
    assert change["status"] == "added" and "+brand new rules" in change["patch"]


# 23/24. config recovery and validation


def test_init_force_replaces_invalid_config(project):
    (project / ".blogus").mkdir()
    (project / ".blogus/config.yaml").write_text("model: [unclosed\n")
    assert blogus(project, "status").exit_code == 2
    assert blogus(project, "init", "--force").exit_code == 0
    assert blogus(project, "status").exit_code == 0


def test_scan_exclude_string_and_bad_variable_names(project):
    (project / ".blogus").mkdir()
    (project / ".blogus/config.yaml").write_text("scan:\n  exclude: src/\n")
    ids = [
        a["id"] for a in json.loads(blogus(project, "scan", "--json").stdout)["data"]["artifacts"]
    ]
    assert not any(i.startswith("src/") for i in ids)
    (project / "prompts/bad.prompt").write_text(
        "---\nname: bad\nvariables:\n  - name: [x]\n---\nHi\n"
    )
    r = blogus(project, "check", "--json")
    assert r.exit_code == 1
    assert any(f["code"] == "prompt.parse" for f in json.loads(r.stdout)["findings"])


# 26/27. the API client never leaks the token


def test_reflected_token_is_redacted():
    client = AspClient(
        "https://api.test",
        "aspk_secret",
        httpx.MockTransport(
            lambda r: httpx.Response(403, json={"error": r.headers["authorization"]})
        ),
    )
    with pytest.raises(ApiError) as e:
        client.request("GET", "/v1/x")
    assert "aspk_secret" not in e.value.message


def test_client_refuses_foreign_urls():
    client = AspClient(
        "https://api.test", "aspk_secret", httpx.MockTransport(lambda r: pytest.fail())
    )
    with pytest.raises(ValueError):
        client.request("GET", "https://other.example/v1")
    with pytest.raises(ApiError):
        AspClient("https://user:pw@api.test", None)


# 28. hints keep --path and quote arguments


def test_hints_repeat_explicit_path(project):
    doc = json.loads(blogus(project, "status", "--path", str(project), "--json").stdout)
    assert all("--path" in step for step in doc["next"])


# 29. rendering keeps values literal


def test_render_keeps_backslashes(project):
    r = blogus(project, "render", "summarize", "--var", r"text=C:\new\1", "--json")
    assert r"C:\new\1" in json.loads(r.stdout)["data"]["text"]


# ----------------------------------------------------- round 2 of the review


def test_push_uploads_metadata_derived_from_files_only(git_project, monkeypatch):
    git(git_project, "remote", "add", "origin", "https://github.com/acme/app.git")
    blogus(git_project, "lock")
    path = git_project / ".blogus/prompts.lock"
    data = json.loads(path.read_text())
    data["generator"] = "PRIVATE PROMPT CANARY"
    data["entries"]["AGENTS.md"]["name"] = "PRIVATE PROMPT CANARY"
    path.write_text(json.dumps(data))
    r = account_ops.push(ops.project(git_project), dry_run=True)
    assert r.exit_code == 1 and r.findings[0].code == "push.refused"


def test_same_line_and_closure_bindings_are_hashed():
    same_line = 'import openai\nc = openai.OpenAI()\ns = "OLD"; c.responses.create(input=s)\n'
    closure = (
        "import openai\nc = openai.OpenAI()\ndef outer():\n    def inner():\n"
        "        return c.responses.create(input=s)\n    s = 'OLD'\n    return inner()\n"
    )
    for src in (same_line, closure):
        assert code_hash(src) != code_hash(src.replace("OLD", "NEW"))


def test_changing_an_entry_kind_does_not_hide_drift(project):
    (project / ".blogus").mkdir()
    (project / ".blogus/config.yaml").write_text("lock:\n  kinds: [agent-instructions]\n")
    blogus(project, "lock")
    path = project / ".blogus/prompts.lock"
    data = json.loads(path.read_text())
    data["entries"]["AGENTS.md"]["kind"] = "code"
    path.write_text(json.dumps(data))
    (project / "AGENTS.md").write_text("edited\n")
    assert blogus(project, "verify").exit_code == 1


def test_js_regex_literal_and_template_constants():
    regex = 'const re = /`/;\nclient.messages.create({system: "OLD", messages: []});\n'
    template = "const SYSTEM_PROMPT = `hello ${name} OLD`;\nclient.messages.create({system: SYSTEM_PROMPT});\n"
    for src in (regex, template):
        before = code_hash(src, JSPromptParser)
        assert before and before != code_hash(src.replace("OLD", "NEW"), JSPromptParser)
    division = "const x = a / b / c;\nclient.messages.create({system: 'S'});\n"
    assert len(code_hash(division, JSPromptParser)) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="newlines in file names are POSIX only")
def test_unsupported_file_name_fails_verify(project):
    blogus(project, "lock")
    (project / ".claude/skills/review/extra\nrules.md").write_text("x")
    r = blogus(project, "verify", "--json")
    assert r.exit_code == 1
    assert any(f["code"] == "scan.unsupported-name" for f in json.loads(r.stdout)["findings"])


def test_abort_at_a_prompt_exits_130(project, monkeypatch):
    import click

    from blogus.interfaces.cli import main as cli_main

    monkeypatch.setattr(cli_main, "interactive", lambda: True)
    monkeypatch.setattr(
        click, "confirm", lambda *a, **k: (_ for _ in ()).throw(click.exceptions.Abort())
    )
    r = blogus(project, "fix", "--json")
    assert r.exit_code == 130
    assert json.loads(r.stdout)["error"]["code"] == "interrupted"


def test_no_input_refuses_stdin_dash(project):
    r = blogus(
        project,
        "--no-input",
        "render",
        "summarize",
        "--vars-json",
        "-",
        "--json",
        input='{"text": "x"}',
    )
    assert r.exit_code == 2


def test_discovery_mode_is_reported(project, git_project):
    assert json.loads(blogus(project, "scan", "--json").stdout)["data"]["discovery"] in (
        "git",
        "filesystem",
    )
    assert json.loads(blogus(git_project, "scan", "--json").stdout)["data"]["discovery"] == "git"


def test_diff_handles_non_ascii_new_files(git_project):
    blogus(git_project, "lock")
    git(git_project, "add", "-A")
    git(git_project, "commit", "-qm", "lock")
    (git_project / "prompts/café.prompt").write_text("---\nname: cafe\n---\nBonjour\n")
    doc = json.loads(blogus(git_project, "diff", "--json").stdout)
    [change] = doc["data"]["changes"]
    assert "+Bonjour" in change["patch"]


def test_non_string_prompt_name_is_a_parse_error_not_a_bad_lock(project):
    (project / "prompts/bad.prompt").write_text("---\nname: [bad]\n---\nHi\n")
    assert blogus(project, "check").exit_code == 1
    assert blogus(project, "lock").exit_code == 0
    assert blogus(project, "verify").exit_code == 0


# ----------------------------------------------------- round 3 of the review


def test_fstring_keeps_reassigned_value():
    src = 'import openai\nc = openai.OpenAI()\ns = "FIRST"\ns = "OLD"\nc.responses.create(input=f"Say {s}")\n'
    assert code_hash(src) != code_hash(src.replace("OLD", "NEW"))
    assert code_hash(src) == code_hash(src.replace("FIRST", "OTHER"))  # overwritten: can't reach


def test_reassignment_chains_stay_small():
    src = (
        'import openai\nc = openai.OpenAI()\ns = "a"\n'
        + 's += "x"\n' * 60
        + "c.responses.create(input=s)\n"
    )
    [call] = PythonPromptParser().parse_string(src)
    assert len(call.hash_input) < 1000


def test_python_tools_are_part_of_the_prompt():
    src = 'import openai\nopenai.responses.create(input="x", tools=[{"name": "f", "description": "OLD"}])\n'
    assert code_hash(src) != code_hash(src.replace("OLD", "NEW"))


@pytest.mark.parametrize(
    "src",
    [
        'if (ready) /`/.test(value);\nclient.messages.create({system: "OLD", messages: []});\n',
        "async function f() {\n  const r = t++ / (await client.responses.create({input: 'OLD'})).n;\n}\n",
        "const o = `${(() => {\n  const S = `hi ${n} OLD`;\n  return client.messages.create({system: S});\n})()}`;\n",
        'const opts = { system: "OLD", messages: [] };\nclient.messages.create(opts);\n',
        'let p = "x";\np = "OLD";\nclient.messages.create({system: p});\n',
    ],
    ids=["regex-after-if", "division", "nested-template", "options-object", "reassigned"],
)
def test_js_lexer_misreads_never_hide_a_change(src):
    before = code_hash(src, JSPromptParser)
    assert len(before) == 1 and before != code_hash(src.replace("OLD", "NEW"), JSPromptParser)


@pytest.mark.parametrize("env", ["CI", "BLOGUS_NO_INPUT"])
def test_no_input_env_refuses_stdin_dash(project, monkeypatch, env):
    monkeypatch.setenv(env, "1")
    r = blogus(project, "render", "summarize", "--vars-json", "-", "--json", input='{"text": "x"}')
    assert r.exit_code == 2


def test_github_annotation_properties_are_escaped():
    from blogus.application.result import Finding, Result
    from blogus.interfaces.cli.output import github_annotations

    result = Result(
        "verify", findings=[Finding("x", "error", "m", path="a\n::add-mask::SECRET,b:c")]
    )
    runner = CliRunner()
    import click

    @click.command()
    def emit():
        github_annotations(result)

    out = runner.invoke(emit).output
    assert out.count("\n") == 1 and "::add-mask::" not in out.split("::", 2)[2].split("::")[0]
    assert "%0A%3A%3Aadd-mask%3A%3ASECRET%2Cb%3Ac" in out


@pytest.mark.skipif(sys.platform == "win32", reason="newlines in file names are POSIX only")
def test_lock_refuses_unsupported_names(project):
    (project / ".claude/skills/review/extra\nrules.md").write_text("x")
    r = blogus(project, "lock", "--json")
    assert r.exit_code == 2
    assert json.loads(r.stdout)["error"]["code"] == "unsupported_names"


def test_push_allows_moved_code(git_project):
    git(git_project, "remote", "add", "origin", "https://github.com/acme/app.git")
    blogus(git_project, "lock")
    app = git_project / "src/app.py"
    app.write_text("\n" + app.read_text())
    assert blogus(git_project, "verify").exit_code == 0
    assert account_ops.push(ops.project(git_project), dry_run=True).exit_code == 0


def test_fix_hint_keeps_path(project):
    doc = json.loads(blogus(project, "fix", "--path", str(project), "--json").stdout)
    assert all("--path" in step for step in doc["next"])


@pytest.mark.parametrize(
    "src",
    [
        'const SYSTEM = "OLD";\nconst opts = { messages: [{ role: "system", content: SYSTEM }] };\nclient.chat.completions.create(opts);\n',
        'const SYSTEM = "OLD";\nconst prompt = SYSTEM;\nclient.messages.create({system: prompt});\n',
        'const prompt = "prefix" + "OLD";\nclient.messages.create({system: prompt});\n',
        'const prompt = "prefix" +\n  "OLD";\nclient.messages.create({system: prompt});\n',
        'const tone = "OLD";\nconst prompt = `Be ${tone}.`;\nclient.messages.create({system: prompt});\n',
    ],
    ids=["object-uses-constant", "alias", "concat", "multiline-concat", "template-uses-constant"],
)
def test_js_same_file_dependencies_are_followed(src):
    before = code_hash(src, JSPromptParser)
    assert len(before) == 1 and before != code_hash(src.replace("OLD", "NEW"), JSPromptParser)


# ----------------------------------------------------- round 4 of the review


def test_sibling_branch_assignment_does_not_hide_the_value_read():
    src = (
        'import openai\nc = openai.OpenAI()\ns = "OLD"\nif ready:\n    s = "OTHER"\n'
        "else:\n    c.responses.create(input=s)\n"
    )
    assert code_hash(src) != code_hash(src.replace("OLD", "NEW"))
    tried = (
        'import openai\nc = openai.OpenAI()\ns = "OLD"\ntry:\n    s = load()\n'
        "except Exception:\n    c.responses.create(input=s)\n"
    )
    assert code_hash(tried) != code_hash(tried.replace("OLD", "NEW"))


def test_extraction_limit_falls_back_to_the_whole_file(tmp_path):
    many = ", ".join('{"role": "user", "content": "x"}' for _ in range(3000))
    (tmp_path / "a.py").write_text(
        f'import openai\ns = "OLD"\nopenai.responses.create(input=[{many}, {{"role": "user", "content": s}}])\n'
    )
    before = scan(tmp_path, ("code",))
    assert any(p.code == "code.whole-file" for p in before.problems)
    (tmp_path / "a.py").write_text((tmp_path / "a.py").read_text().replace("OLD", "NEW"))
    after = scan(tmp_path, ("code",))
    assert before.artifacts[0].sha256 != after.artifacts[0].sha256


@pytest.mark.parametrize(
    "src",
    [
        'if (ready) /"/.test(value); client.messages.create({system: "OLD"});\n',
        'if (ready) /`/.test(value);\nclient.messages.create({system: ")) OLD", messages: []});\n',
    ],
    ids=["quote-in-regex", "paren-in-prompt-after-misread"],
)
def test_js_misreads_fall_back_to_the_whole_file(tmp_path, src):
    (tmp_path / "a.js").write_text(src)
    before = scan(tmp_path, ("code",))
    assert before.artifacts
    (tmp_path / "a.js").write_text(src.replace("OLD", "NEW"))
    assert scan(tmp_path, ("code",)).artifacts[0].sha256 != before.artifacts[0].sha256


def test_js_array_and_string_values_differ():
    array = 'const input = [{role: "user", content: "Hello"}];\nclient.responses.create({input});\n'
    string = (
        'const input = \'[{role: "user", content: "Hello"}]\';\nclient.responses.create({input});\n'
    )
    assert code_hash(array, JSPromptParser) != code_hash(string, JSPromptParser)


def test_js_object_after_comment_and_nested_constant():
    for src in (
        'const opts = /* c */ {system: "OLD"};\nclient.messages.create(opts);\n',
        'const S = "OLD";\nconst opts = {system: S};\nclient.messages.create(opts);\n',
    ):
        assert code_hash(src, JSPromptParser) != code_hash(
            src.replace("OLD", "NEW"), JSPromptParser
        )


def test_fix_never_writes_into_template_text(tmp_path):
    src = 'const doc = `\nclient.messages.create({system: "example"});\n`;\n'
    (tmp_path / "a.js").write_text(src)
    assert blogus(tmp_path, "fix", "--yes").exit_code == 0
    assert (tmp_path / "a.js").read_text() == src


def test_unknown_candidates_are_bounded(tmp_path):
    src = (
        "import openai\n"
        + "s, = values\n" * 500
        + "def f():\n    openai.responses.create(input=["
        + ", ".join(["s"] * 500)
        + "])\n"
    )
    [call] = PythonPromptParser().parse_string(src)
    assert len(call.hash_input) < 100_000


# ------------------------------------------ site review 3 and API review


@pytest.mark.parametrize(
    "src",
    [
        'let prompt = "Be helpful.";\nprompt += "OLD";\nclient.responses.create({input: prompt});\n',
        'const { system } = { system: "OLD" };\nclient.messages.create({system});\n',
        'const opts = {};\nopts.system = "OLD";\nclient.messages.create(opts);\n',
    ],
    ids=["plus-equals", "destructuring", "property-assignment"],
)
def test_js_assignment_forms(src):
    assert code_hash(src, JSPromptParser) != code_hash(src.replace("OLD", "NEW"), JSPromptParser)


@pytest.mark.parametrize(
    "src",
    [
        'import openai\nprompt = {"text": "OLD"}\nopenai.responses.create(input=prompt["text"])\n',
        'import openai\nclass C: pass\ncfg = C()\ncfg.text = "OLD"\nopenai.responses.create(input=cfg.text)\n',
        'import openai\np = {}\np["text"] = "OLD"\nopenai.responses.create(input=p)\n',
    ],
    ids=["subscript", "attribute", "item-assignment"],
)
def test_python_subscripts_and_attributes(src):
    assert code_hash(src) != code_hash(src.replace("OLD", "NEW"))


def test_names_with_control_characters_are_cleaned(project):
    (project / "prompts/x.prompt").write_text('---\nname: "a\\0b"\n---\nHi\n')
    assert blogus(project, "lock").exit_code == 0
    assert blogus(project, "verify").exit_code == 0


@pytest.mark.parametrize(
    "src",
    [
        'import openai\nprompt = "OLD"\nopenai.responses.create(input=prompt if flag else "fallback")\n',
        'import openai\nprompt, other = "OLD", "other"\nopenai.responses.create(input=prompt)\n',
        'import openai\ndef build():\n    return "OLD"\nopenai.responses.create(input=build())\n',
        'import openai\np = None\nopenai.responses.create(input=p or "OLD")\n',
    ],
    ids=["conditional", "tuple-unpacking", "local-function", "or"],
)
def test_python_expressions_followed(src):
    assert code_hash(src) != code_hash(src.replace("OLD", "NEW"))


def test_mcp_exec_announces_the_provider(project, monkeypatch, capsys):
    import types

    async def acompletion(**kw):
        msg = types.SimpleNamespace(content="ok")
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=None)

    monkeypatch.setitem(
        sys.modules,
        "litellm",
        types.SimpleNamespace(
            acompletion=acompletion, validate_environment=lambda m: {"keys_in_environment": True}
        ),
    )
    out = Server(project, allow_llm=True).call(
        {"name": "blogus_exec", "arguments": {"name": "summarize", "vars": {"text": "x"}}}
    )
    assert out["isError"] is False
    assert "sending prompt 'summarize'" in capsys.readouterr().err


# ----------------------------------------------------- round 5 of the review


@pytest.mark.parametrize(
    "src",
    [
        'import openai\nclient = openai.OpenAI()\ns = "first"\nfor i in range(2):\n    client.responses.create(input=s)\n    s = "OLD"\n',
        'import openai\nclient = openai.OpenAI()\nfor s in ["OLD"]:\n    client.responses.create(input=s)\n',
        'import openai\nclient = openai.OpenAI()\ns = "OLD"\nready and (s := "OTHER")\nclient.responses.create(input=s)\n',
        'import openai\nclient = openai.OpenAI()\ns = "OLD"\nclient.responses.create(input="Say %s" % s)\n',
        'import openai\nclient = openai.OpenAI()\nm = [{"role": "user", "content": "OLD"}]\nclient.responses.create(input=[*m])\n',
    ],
    ids=["loop-carried", "for-target", "walrus-in-and", "percent-format", "spread"],
)
def test_python_round5_forms(src):
    assert code_hash(src) != code_hash(src.replace("OLD", "NEW"))


def test_fstring_format_spec_and_conversion_count():
    src = 'import openai\nopenai.responses.create(input=f"Score: {x:.2f} {y!s}")\n'
    assert code_hash(src) != code_hash(src.replace(".2f", ".4f"))
    assert code_hash(src) != code_hash(src.replace("!s", "!r"))


@pytest.mark.parametrize(
    "src",
    [
        'client.messages\n    .create({system: "OLD"});\n',
        'const {system = "fallback"} = {system: "OLD"};\nclient.messages.create({system});\n',
        'const tone = "OLD";\nconst prompt = `${({}).x || tone}`;\nclient.messages.create({system: prompt});\n',
    ],
    ids=["multiline-chain", "destructuring-default", "template-interpolation"],
)
def test_js_round5_forms(src):
    before = code_hash(src, JSPromptParser)
    assert len(before) == 1 and before != code_hash(src.replace("OLD", "NEW"), JSPromptParser)


def test_js_comment_like_regex_falls_back_to_whole_file(tmp_path):
    src = 'if (ready) /[/*]/.test(value);\nclient.messages.create({system: "OLD"});\n'
    (tmp_path / "a.js").write_text(src)
    before = scan(tmp_path, ("code",)).artifacts
    (tmp_path / "a.js").write_text(src.replace("OLD", "NEW"))
    assert before and scan(tmp_path, ("code",)).artifacts[0].sha256 != before[0].sha256


def test_js_syntax_distinctions():
    t = 'const name = "w";\nconst prompt = `Hi ${name}`;\nclient.responses.create({input: prompt});\n'
    q = "const name = \"w\";\nconst prompt = 'Hi ${name}';\nclient.responses.create({input: prompt});\n"
    assert code_hash(t, JSPromptParser) != code_hash(q, JSPromptParser)
    a = 'let prompt = "x";\nprompt += "second";\nclient.responses.create({input: prompt});\n'
    assert code_hash(a, JSPromptParser) != code_hash(a.replace("+=", "="), JSPromptParser)
    b = 'const opts = {system: "first"};\nopts.system = "second";\nclient.messages.create(opts);\n'
    assert code_hash(b, JSPromptParser) != code_hash(
        b.replace("opts.system", "opts.model"), JSPromptParser
    )


def test_fix_does_not_write_into_a_template_around_a_call(tmp_path):
    src = 'const r = `Prefix\n${await client.responses.create({input: "hello"})}\nSuffix`;\n'
    (tmp_path / "a.js").write_text(src)
    assert blogus(tmp_path, "fix", "--yes").exit_code == 0
    assert (tmp_path / "a.js").read_text() == src


def test_whole_file_artifacts_get_no_marker_churn(tmp_path):
    deep = "[" * 14 + '"x"' + "]" * 14
    (tmp_path / "a.py").write_text(f"import openai\nopenai.responses.create(input={deep})\n")
    for _ in range(2):
        assert blogus(tmp_path, "fix", "--yes").exit_code == 0
    doc = json.loads(blogus(tmp_path, "check", "--json").stdout)
    assert not [f for f in doc["findings"] if f["code"] == "marker.outdated"]


# ------------------------------------------- final calibrated review (round 6)


def test_python_comprehension_dependencies():
    src = (
        'import openai\nc = openai.OpenAI()\nexamples = ["OLD"]\n'
        'messages = [{"role": "user", "content": t} for t in examples]\n'
        'c.chat.completions.create(model="m", messages=messages)\n'
    )
    assert code_hash(src) != code_hash(src.replace("OLD", "NEW"))


@pytest.mark.parametrize(
    "src",
    [
        'const prompts = ["OLD"];\nfor (const prompt of prompts) {\n  await generateText({model, prompt});\n}\n',
        'type C = {system: string};\nconst opts: C = {system: "OLD"};\nconst {system}: C = opts;\ngenerateText({model, system});\n',
        'const opts: {system: string} = {system: "OLD"};\nclient.messages.create(opts);\n',
        'import { generateText as gen } from "ai";\nawait gen({model, prompt: "OLD"});\n',
    ],
    ids=["for-of", "typed-destructuring", "inline-type", "import-alias"],
)
def test_js_common_forms(src):
    before = code_hash(src, JSPromptParser)
    assert len(before) == 1 and before != code_hash(src.replace("OLD", "NEW"), JSPromptParser)


def test_fix_leaves_jsx_alone(tmp_path):
    src = (
        "async function View() {\n  return <pre>\n"
        '    {(await generateText({model, prompt: "hello"})).text}\n  </pre>;\n}\n'
    )
    (tmp_path / "v.tsx").write_text(src)
    assert blogus(tmp_path, "fix", "--yes").exit_code == 0
    assert (tmp_path / "v.tsx").read_text() == src
