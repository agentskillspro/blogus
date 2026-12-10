"""blogus.load_prompt and the .prompt parser."""

import pytest

from blogus import load_prompt
from blogus.application import operations as ops
from blogus.domain.services.prompt_parser import PromptParseError, PromptParser
from blogus.runtime import PromptChanged


def test_load_prompt_fills_variables(project):
    messages = load_prompt("summarize", root=project, text="The meeting moved to Tuesday.")
    assert [m["role"] for m in messages] == ["system", "user"]
    assert messages[1]["content"].endswith("The meeting moved to Tuesday.")


def test_load_prompt_verify_rejects_unlocked_edits(project):
    ops.lock(ops.project(project))
    assert load_prompt("summarize", root=project, verify=True, text="x")
    path = project / "prompts/summarize.prompt"
    path.write_text(path.read_text().replace("three", "five"))
    with pytest.raises(PromptChanged):
        load_prompt("summarize", root=project, verify=True, text="x")


def test_parser_reads_crlf_and_optional_model():
    parsed = PromptParser().parse_string("---\r\nname: x\r\n---\r\nHi {{who}}\r\n")
    assert parsed.metadata.name == "x"
    assert parsed.metadata.model.id is None
    assert PromptParser().extract_variables(parsed.content) == ["who"]


def test_parser_rejects_bad_front_matter():
    with pytest.raises(PromptParseError):
        PromptParser().parse_string("---\nname: [unclosed\n---\nbody")
    with pytest.raises(PromptParseError):
        PromptParser().parse_string("---\n- a list\n---\nbody")
    with pytest.raises(PromptParseError):
        PromptParser().parse_string("---\nmodel:\n  temperature: hot\n---\nbody")


def test_write_file_round_trips(tmp_path):
    from blogus.domain.services.prompt_parser import ModelConfig, PromptMetadata

    path = tmp_path / "p.prompt"
    PromptParser().write_file(
        path, PromptMetadata(name="p", model=ModelConfig(id="openai/gpt-5")), "Hello"
    )
    parsed = PromptParser().parse_file(path)
    assert parsed.metadata.model.id == "openai/gpt-5"
    assert parsed.content == "Hello"
    assert "temperature" not in path.read_text()
