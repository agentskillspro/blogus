"""AgentSkillsPro credentials and API client (no network: httpx.MockTransport)."""

import json
import os
import stat
import sys

import httpx
import pytest

from blogus.application import account_ops
from blogus.application import operations as ops
from blogus.infrastructure.asp import config as asp
from blogus.infrastructure.asp.client import AspClient, check_transport
from blogus.infrastructure.git.repo import sanitize_remote
from blogus.shared.exceptions import ApiError, NeedsConfirmation, NotSignedIn
from tests.conftest import git


def transport(handler):
    return httpx.MockTransport(handler)


# ------------------------------------------------------------------- config


def test_store_preserves_other_keys_and_is_private(tmp_path):
    path = asp.config_path()
    path.parent.mkdir(parents=True)
    path.write_text('theme = "dark"\n')
    asp.store("aspk_1", "ws_1", asp.DEFAULT_API_URL)
    text = path.read_text()
    assert 'theme = "dark"' in text and 'token = "aspk_1"' in text
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert asp.clear() is True
    assert 'theme = "dark"' in path.read_text() and "token" not in path.read_text()


def test_clear_removes_file_when_nothing_else_is_left():
    asp.store("aspk_1", None, asp.DEFAULT_API_URL)
    asp.clear()
    assert not asp.config_path().exists()


def test_saved_token_only_goes_to_its_endpoint(monkeypatch):
    asp.store("aspk_prod", "ws", asp.DEFAULT_API_URL)
    assert asp.token() == "aspk_prod"
    monkeypatch.setenv("ASP_API_URL", "https://evil.example.com")
    assert asp.token() is None
    monkeypatch.setenv("ASP_API_KEY", "aspk_env")
    assert asp.token() == "aspk_env"


def test_token_written_by_serum_without_endpoint_is_for_default_api():
    path = asp.config_path()
    path.parent.mkdir(parents=True)
    path.write_text('token = "aspk_serum"\nworkspace_id = "ws"\n')
    assert asp.token() == "aspk_serum"
    assert asp.saved_token("http://localhost:8080") is None


def test_platform_config_dir_follows_xdg(monkeypatch, tmp_path):
    monkeypatch.delenv("ASP_CONFIG_DIR")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert asp.config_path() == tmp_path / "xdg" / "agentskillspro" / "config.toml"


# ------------------------------------------------------------------- client


def test_https_required_except_localhost():
    check_transport("https://api.agentskillspro.com")
    check_transport("http://localhost:8080")
    with pytest.raises(ApiError):
        check_transport("http://api.agentskillspro.com")


@pytest.mark.parametrize(
    "status,code",
    [
        (401, "not_signed_in"),
        (403, "forbidden"),
        (429, "rate_limited"),
        (422, "rejected"),
        (500, "server"),
        (302, "redirect"),
    ],
)
def test_status_codes_map_to_errors(status, code):
    client = AspClient(
        "https://api.test",
        "t",
        transport(lambda r: httpx.Response(status, json={})),
        sleep=lambda s: None,
    )
    with pytest.raises(ApiError) as e:
        client.request("POST", "/x")
    assert e.value.code == code
    assert isinstance(e.value, NotSignedIn) == (status == 401)


def test_gets_retry_on_cold_start_but_posts_do_not():
    calls = []

    def handler(request):
        calls.append(request.method)
        return (
            httpx.Response(503)
            if len(calls) < 3
            else httpx.Response(200, json={"capabilities": ["x"]})
        )

    client = AspClient("https://api.test", None, transport(handler), sleep=lambda s: None)
    assert client.capabilities() == ["x"]
    assert calls == ["GET", "GET", "GET"]
    calls.clear()
    with pytest.raises(ApiError):
        AspClient(
            "https://api.test",
            None,
            transport(lambda r: (calls.append(1), httpx.Response(503))[1]),
            sleep=lambda s: None,
        ).request("POST", "/x")
    assert calls == [1]


def test_bearer_token_sent():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        seen["ua"] = request.headers.get("user-agent")
        return httpx.Response(200, json={"workspace_id": "ws"})

    AspClient("https://api.test", "aspk_x", transport(handler)).session()
    assert seen["auth"] == "Bearer aspk_x"
    assert seen["ua"].startswith("blogus/")


def test_require_capability():
    client = AspClient(
        "https://api.test",
        None,
        transport(lambda r: httpx.Response(200, json={"capabilities": []})),
    )
    with pytest.raises(ApiError) as e:
        client.require("blogus_locks")
    assert e.value.code == "unsupported"


def test_device_poll_states():
    codes = {"p": 428, "s": 429, "d": 403, "e": 410}

    def handler(request):
        dc = json.loads(request.content)["device_code"]
        if dc == "g":
            return httpx.Response(
                200, json={"status": "granted", "token": "aspk_new", "workspace_id": "ws"}
            )
        return httpx.Response(codes[dc], json={})

    client = AspClient("https://api.test", None, transport(handler))
    assert [client.device_poll(c)[0] for c in "psdeg"] == [
        "pending",
        "slow_down",
        "denied",
        "expired",
        "granted",
    ]


# ------------------------------------------------------------------ account


def test_login_without_terminal_explains_ci_options():
    with pytest.raises(NeedsConfirmation) as e:
        account_ops.login(None, interactive=False, wait=False, notify=lambda m: None)
    assert any("ASP_API_KEY" in step for step in e.value.next)


def _session_api(monkeypatch, seen):
    def handler(request):
        seen.append(request.headers.get("authorization"))
        return httpx.Response(200, json={"workspace_id": "ws_1", "email": "a@example.com"})

    real = AspClient
    monkeypatch.setattr(
        account_ops, "AspClient", lambda base, token: real(base, token, transport(handler))
    )


def test_login_with_key_from_stdin(monkeypatch, tmp_path):
    from click.testing import CliRunner

    from blogus.interfaces.cli.main import cli

    monkeypatch.delenv("CI", raising=False)
    seen = []
    _session_api(monkeypatch, seen)
    r = CliRunner().invoke(cli, ["login", "--with-key", "-", "--json"], input="aspk_piped\n")
    doc = json.loads(r.stdout)
    assert r.exit_code == 0 and doc["ok"], r.output
    assert seen == ["Bearer aspk_piped"]
    assert 'token = "aspk_piped"' in asp.config_path().read_text()


def test_login_with_key_from_empty_stdin_is_a_usage_error(monkeypatch):
    from click.testing import CliRunner

    from blogus.interfaces.cli.main import cli

    monkeypatch.delenv("CI", raising=False)
    seen = []
    _session_api(monkeypatch, seen)
    r = CliRunner().invoke(cli, ["login", "--with-key", "-", "--json"], input="\n")
    doc = json.loads(r.stdout)
    assert r.exit_code == 2 and doc["error"]["code"] == "invalid_input"
    assert seen == []  # nothing was sent


def test_login_with_key_from_stdin_in_ci_points_at_asp_api_key(monkeypatch):
    from click.testing import CliRunner

    from blogus.interfaces.cli.main import cli

    monkeypatch.setenv("CI", "true")
    r = CliRunner().invoke(cli, ["login", "--with-key", "-", "--json"], input="aspk_x\n")
    doc = json.loads(r.stdout)
    assert r.exit_code == 2 and "ASP_API_KEY" in doc["error"]["next"][0]


def test_whoami_signed_out_is_not_an_error():
    r = account_ops.whoami()
    assert r.exit_code == 0 and r.data["signed_in"] is False


def test_push_refuses_a_stale_lock(git_project):
    ops.lock(ops.project(git_project))
    (git_project / "AGENTS.md").write_text("changed\n")
    r = account_ops.push(ops.project(git_project), dry_run=True)
    assert r.exit_code == 1
    assert r.findings[0].code == "push.refused"


def test_push_dry_run_sends_nothing_and_has_no_prompt_text(git_project):
    git(git_project, "remote", "add", "origin", "https://user:ghp_secret@github.com/acme/app.git")
    ops.lock(ops.project(git_project))
    r = account_ops.push(ops.project(git_project), dry_run=True)
    assert r.exit_code == 0
    assert r.data["repo"]["remote"] == "https://github.com/acme/app.git"
    assert r.data["dry_run"] is True


def test_push_posts_lock_with_idempotency_key(git_project, monkeypatch):
    git(git_project, "remote", "add", "origin", "git@github.com:acme/app.git")
    ops.lock(ops.project(git_project))
    sent = {}

    def handler(request):
        if request.url.path == "/v1/capabilities":
            return httpx.Response(200, json={"capabilities": ["blogus_locks"]})
        sent["body"] = json.loads(request.content)
        sent["key"] = request.headers["idempotency-key"]
        return httpx.Response(201, json={"id": "bl_1", "url": "https://console/x", "created": True})

    real = AspClient
    monkeypatch.setattr(
        account_ops, "AspClient", lambda base, token: real(base, token, transport(handler))
    )
    monkeypatch.setenv("ASP_API_KEY", "aspk_ci")
    r = account_ops.push(ops.project(git_project))
    assert r.data["id"] == "bl_1"
    assert sent["key"] == sent["body"]["lock_sha256"]
    assert sent["body"]["repo"]["remote"] == "git@github.com:acme/app.git"
    assert "Acme" not in json.dumps(sent["body"])  # prompt text never leaves


def test_sanitize_remote():
    assert sanitize_remote("https://x:tok@github.com/a/b.git") == "https://github.com/a/b.git"
    assert (
        sanitize_remote("ssh://git@host/a.git") == "ssh://git@host/a.git"
    )  # a user name, not a secret
    assert sanitize_remote("ssh://git:pw@host/a.git") == "ssh://host/a.git"
    assert sanitize_remote("HTTPS://u:s@Example.org/r.git") == "https://example.org/r.git"
    assert sanitize_remote("https://u:p@ss@example.org/r.git?t=1") == "https://example.org/r.git"
    assert sanitize_remote("git@github.com:a/b.git") == "git@github.com:a/b.git"
