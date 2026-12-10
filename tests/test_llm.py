"""Commands that call a model: no real provider calls, ever."""

import json
import os
import sys
import types

import pytest
from click.testing import CliRunner

from blogus.interfaces.cli.main import cli


def invoke(project, *args):
    old = os.getcwd()
    os.chdir(project)
    try:
        return CliRunner().invoke(cli, list(args), catch_exceptions=False)
    finally:
        os.chdir(old)


@pytest.fixture
def fake_litellm(monkeypatch):
    calls = []

    async def acompletion(**kwargs):
        calls.append(kwargs)
        message = types.SimpleNamespace(
            content='{"goal": "g", "goal_alignment": 8, "effectiveness": 7, '
            '"issues": [], "suggestions": ["be specific"], '
            '"cases": [{"inputs": {"text": "t"}, "expected": "e", "why": "w"}]}'
        )
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=message)],
            usage=types.SimpleNamespace(prompt_tokens=3, completion_tokens=5),
        )

    def validate_environment(model):
        if model.startswith("nokey/"):
            return {"keys_in_environment": False, "missing_keys": ["NOKEY_API_KEY"]}
        return {"keys_in_environment": True, "missing_keys": []}

    module = types.SimpleNamespace(
        acompletion=acompletion, validate_environment=validate_environment
    )
    monkeypatch.setitem(sys.modules, "litellm", module)
    return calls


def test_missing_extra_is_exit_2_with_install_hint(project, monkeypatch):
    monkeypatch.setitem(sys.modules, "litellm", None)  # import fails
    r = invoke(project, "exec", "summarize", "--var", "text=x", "--json")
    assert r.exit_code == 2
    doc = json.loads(r.stdout)
    assert doc["error"]["code"] == "llm_extra_missing"
    assert "blogus[llm]" in doc["next"][0]


def test_missing_provider_key_fails_fast(project, fake_litellm):
    r = invoke(project, "exec", "summarize", "--var", "text=x", "--model", "nokey/m", "--json")
    assert r.exit_code == 2
    assert json.loads(r.stdout)["error"]["code"] == "provider_key_missing"
    assert fake_litellm == []


def test_exec_announces_the_provider_and_records_it(project, fake_litellm):
    r = invoke(project, "exec", "summarize", "--var", "text=hello", "--json")
    assert r.exit_code == 0
    assert "sending prompt 'summarize' to anthropic/claude-sonnet-5-5" in r.stderr
    doc = json.loads(r.stdout)
    assert doc["data"]["sent_to_provider"] == {
        "model": "anthropic/claude-sonnet-5-5",
        "source": "default",
    }
    assert fake_litellm[0]["messages"][1]["content"].endswith("hello")


def test_exec_dry_run_calls_nothing(project, fake_litellm):
    r = invoke(project, "exec", "summarize", "--var", "text=hello", "--dry-run", "--json")
    assert r.exit_code == 0
    assert fake_litellm == []


def test_compare_needs_two_models(project, fake_litellm):
    r = invoke(project, "compare", "summarize", "-m", "a/b", "--var", "text=x", "--json")
    assert r.exit_code == 2
    r = invoke(
        project, "compare", "summarize", "-m", "a/b", "-m", "c/d", "--var", "text=x", "--json"
    )
    assert r.exit_code == 0
    assert [x["model"] for x in json.loads(r.stdout)["data"]["results"]] == ["a/b", "c/d"]


def test_analyze_and_test(project, fake_litellm):
    doc = json.loads(invoke(project, "analyze", "summarize", "--json").stdout)
    assert doc["data"]["goal_alignment"] == 8
    doc = json.loads(invoke(project, "test", "summarize", "--json").stdout)
    assert doc["data"]["cases"][0]["inputs"] == {"text": "t"}
