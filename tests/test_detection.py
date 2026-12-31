"""Finding prompts: files, skills, instruction files and LLM calls in code."""

from pathlib import Path

import pytest

from blogus.domain.services.detection_engine import scan
from blogus.infrastructure.fs.walk import list_files
from blogus.infrastructure.parsers.instruction_files import (
    find_skills,
    frontmatter,
    instruction_tool,
)
from blogus.infrastructure.parsers.js_parser import JSPromptParser
from blogus.infrastructure.parsers.python_parser import PythonPromptParser, match_api


def test_scan_finds_every_kind_and_skips_node_modules(project):
    result = scan(project)
    ids = [a.id for a in result.artifacts]
    assert ids == sorted(ids)
    assert ids == [
        ".claude/skills/review/SKILL.md",
        ".cursor/rules/style.mdc",
        "AGENTS.md",
        "CLAUDE.md",
        "prompts/summarize.prompt",
        "src/app.py#answer",
        "web/classify.ts#classify",
    ]
    assert not any("node_modules" in a.path for a in result.artifacts)


def test_scan_respects_gitignore_and_config_excludes(git_project):
    (git_project / "generated").mkdir()
    (git_project / "generated" / "AGENTS.md").write_text("built\n")
    (git_project / "drafts").mkdir()
    (git_project / "drafts" / "AGENTS.md").write_text("draft\n")
    (git_project / ".gitignore").write_text("node_modules/\ngenerated/\n")
    ids = [a.id for a in scan(git_project, exclude=["src/"]).artifacts]
    assert "generated/AGENTS.md" not in ids  # ignored by git
    assert "drafts/AGENTS.md" in ids  # untracked but not ignored
    assert "src/app.py#answer" not in ids  # excluded by config
    assert "AGENTS.md" in ids


def test_skill_hash_covers_reference_files(project):
    before = {a.id: a for a in scan(project).artifacts}[".claude/skills/review/SKILL.md"]
    assert sorted(before.files) == ["SKILL.md", "references/checklist.md"]
    (project / ".claude/skills/review/references/checklist.md").write_text("changed\n")
    after = {a.id: a for a in scan(project).artifacts}[".claude/skills/review/SKILL.md"]
    assert after.sha256 != before.sha256
    assert after.files["SKILL.md"] == before.files["SKILL.md"]


def test_skill_name_comes_from_front_matter():
    assert frontmatter("---\nname: x\ndescription: y\n---\nbody") == {
        "name": "x",
        "description": "y",
    }
    assert frontmatter("no front matter") is None
    assert frontmatter("\ufeff---\r\nname: x\r\n---\r\n") == {"name": "x"}


def test_find_skills_groups_files_and_drops_junk():
    files = ["a/SKILL.md", "a/ref.md", "a/.DS_Store", "a/__pycache__/x.pyc", "b.md"]
    [skill] = find_skills(files)
    assert skill.directory == "a"
    assert skill.files == ["SKILL.md", "ref.md"]


def test_instruction_files_match_at_any_depth():
    assert instruction_tool("AGENTS.md") == "generic"
    assert instruction_tool("packages/api/AGENTS.md") == "generic"
    assert instruction_tool("apps/web/.cursor/rules/x.mdc") == "cursor"
    assert instruction_tool(".github/copilot-instructions.md") == "copilot"
    assert instruction_tool(".claude/commands/deploy.md") == "claude"
    assert instruction_tool("docs/agents.md") is None
    assert instruction_tool("README.md") is None


def test_walker_without_git_prunes_dependency_folders(tmp_path):
    for rel in ["a.py", "node_modules/x/SKILL.md", ".venv/lib/x.py", "src/b.py"]:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
    assert list_files(tmp_path) == ["a.py", "src/b.py"]


def test_python_resolves_prompt_constants():
    src = """
import anthropic
SYSTEM = "Be terse."
def reply(q):
    return anthropic.Anthropic().messages.create(model="m", system=SYSTEM, messages=[{"role": "user", "content": q}])
"""
    [d] = PythonPromptParser().parse_string(src)
    assert d.api_type == "anthropic"
    assert d.function_name == "reply"
    assert "Be terse." in d.prompt_text


def test_python_ignores_lookalike_calls():
    src = """
from django.db import models
User.objects.create("someone")
get_completion("hello")
"""
    assert PythonPromptParser().parse_string(src) == []


def test_python_api_matching():
    assert match_api(["client", "chat", "completions", "create"]) == "openai"
    assert match_api(["client", "responses", "create"]) == "openai"
    assert match_api(["litellm", "acompletion"]) == "litellm"
    assert match_api(["completion"]) is None
    assert match_api(["objects", "create"]) is None


def test_python_detects_langchain_chat_model_calls():
    src = """
from langchain_core.messages import HumanMessage, SystemMessage
def reply(llm, q):
    return llm.invoke([SystemMessage(content="Be terse."), HumanMessage(content=q)])
"""
    [d] = PythonPromptParser().parse_string(src)
    assert d.api_type == "langchain"
    assert d.function_name == "reply"
    assert "Be terse." in d.prompt_text
    changed = PythonPromptParser().parse_string(src.replace("Be terse.", "Be verbose."))
    assert changed[0].hash_input != d.hash_input  # the message list is hashed as the prompt


def test_python_detects_langchain_async_calls():
    src = """
async def reply(llm, q):
    await llm.ainvoke([("system", "Be terse."), ("human", q)])
    async for chunk in llm.astream([("human", q)]):
        yield chunk
"""
    found = PythonPromptParser().parse_string(src)
    assert [d.api_type for d in found] == ["langchain", "langchain"]


def test_python_detects_langchain_name_bound_message_list():
    src = """
from langchain_core.messages import HumanMessage, SystemMessage
MESSAGES = [SystemMessage(content="Be terse.")]
def reply(llm, q):
    messages = [HumanMessage(content=q)]
    llm.stream(MESSAGES)
    return llm.invoke(messages)
"""
    found = PythonPromptParser().parse_string(src)
    assert [d.api_type for d in found] == ["langchain", "langchain"]
    assert "Be terse." in found[0].prompt_text


def test_python_ignores_langchain_dict_input():
    # A dict argument is a runnable chain's input, not a chat model's message
    # list: matching it would flag far too many unrelated .invoke calls.
    src = """
def run(chain, llm, messages):
    chain.invoke({"question": "hi"})
    payload = {"question": "hi"}
    chain.ainvoke(payload)
    llm.invoke(messages)  # bound elsewhere: not known to be a list
"""
    assert PythonPromptParser().parse_string(src) == []


def test_python_responses_parse_and_stream():
    src = """
client.responses.parse(input="one")
with client.responses.stream(input="two"):
    pass

async def run():
    await client.responses.parse(input="three")
    async with client.responses.stream(input="four"):
        pass
"""
    calls = PythonPromptParser().parse_string(src)
    assert [c.api_type for c in calls] == ["openai"] * 4
    assert [c.payload for c in calls] == [{"input": s} for s in ("one", "two", "three", "four")]


@pytest.mark.parametrize(
    "callee",
    [
        "client.chat.completions.create",
        "instructor.chat.completions.parse",
        "openai.ChatCompletion.create",
        "client.messages.create",
        "client.messages.stream",
        "client.responses.create",
        "client.responses.parse",
        "client.responses.stream",
        "litellm.completion",
        "litellm.acompletion",
        "litellm.text_completion",
        "litellm.atext_completion",
        "litellm.responses",
        "litellm.adapter.completion",
    ],
)
def test_python_fallback_recognizes_provider_calls(callee):
    for name in (callee, callee.replace(".", " . "), callee.replace(".", "\n    .")):
        src = f"if :\n{name} (prompt='hello')"
        [call] = PythonPromptParser().parse_string(src)
        assert call.incomplete
        assert call.line_number == 2
        assert call.end_line == 2 + name.count("\n")


def test_python_fallback_counts_calls_and_skips_comments_and_lookalikes():
    src = """if :
    # client.messages.stream()
other_messages.stream()
client.messages.stream(); client.chat.completions.parse()
"""
    calls = PythonPromptParser().parse_string(src)
    assert [call.line_number for call in calls] == [4, 4]
    assert all(call.incomplete for call in calls)


def test_python_responses_in_unparseable_file():
    src = """if :
client.responses.parse(input="a")
client.responses.stream(input="b")
other_responses.parse(input="skip")
"""
    calls = PythonPromptParser().parse_string(src)
    assert [c.line_number for c in calls if c.incomplete] == [2, 3]


def test_js_responses_parse_and_stream():
    src = """
client.responses.parse({input: "one"});
client.responses.stream({input: "two"});
async function run() {
    await client.responses.parse({input: "three"});
    await client.responses.stream({input: "four"});
}
"""
    calls = JSPromptParser().parse_string(src)
    assert [c.api_type for c in calls] == ["openai"] * 4
    assert [c.line_number for c in calls] == [2, 3, 5, 6]


def test_python_marker_attaches_to_the_call_below():
    src = """
import openai
# @blogus:greeting sha256:0123456789abcdef
openai.chat.completions.create(model="m", messages=[{"role": "user", "content": "hi"}])
# @blogus:orphan sha256:0123456789abcdef
x = 1
"""
    found = PythonPromptParser().parse_string(src)
    call = next(d for d in found if d.detection_type == "llm_call")
    assert call.linked_prompt == "greeting"
    assert [d.linked_prompt for d in found if d.detection_type == "marker"] == ["orphan"]


def test_js_reports_each_call_once_and_folds_in_constants(project):
    found = JSPromptParser().parse_file(project / "web/classify.ts")
    assert len(found) == 1
    assert found[0].api_type == "anthropic"
    assert "Classify the ticket" in found[0].prompt_text
    assert found[0].function_name == "classify"


def test_js_openai_call_not_double_counted():
    src = "const r = await openai.chat.completions.create({ messages: [{ role: 'user', content: 'hi' }] });"
    found = JSPromptParser().parse_string(src)
    assert [d.api_type for d in found] == ["openai"]
    assert found[0].messages == [{"role": "user", "content": "hi"}]


def test_code_ids_are_unique_per_file(tmp_path):
    (tmp_path / "x.py").write_text(
        "import openai\n"
        "def f():\n"
        "    openai.chat.completions.create(messages=[{'role': 'user', 'content': 'a'}])\n"
        "    openai.chat.completions.create(messages=[{'role': 'user', 'content': 'b'}])\n"
    )
    assert [a.id for a in scan(Path(tmp_path), ("code",)).artifacts] == ["x.py#f", "x.py#f-2"]


# ------------------------------------------------- wrappers and coverage gaps

WRAPPED_PROPERTY = """
from typing import Any

PROMPT = "Write one scenario for {citation}."


def _litellm_completion():
    import litellm

    return litellm.completion


class Generator:
    def __init__(self, model, completion=None):
        self.model = model
        self._completion = completion

    @property
    def completion(self):
        if self._completion is None:
            self._completion = _litellm_completion()
        return self._completion

    def scenario(self, p) -> Any:
        prompt = PROMPT.format(citation=p.citation)
        return self.completion(model=self.model, messages=[{"role": "user", "content": prompt}])
"""


def test_call_through_a_property_returning_the_sdk_function_is_detected():
    # regllm-style: the client function comes from a property, built by a helper.
    found = PythonPromptParser().parse_string(WRAPPED_PROPERTY, "gen.py")
    assert [(d.api_type, d.function_name) for d in found] == [("litellm", "scenario")]
    assert "Write one scenario for {citation}." in found[0].prompt_text


def test_call_through_aliases_and_self_attributes_is_detected():
    src = """
import litellm
from openai import OpenAI
from litellm import acompletion

complete = litellm.completion
client = OpenAI()


def make_create():
    return client.chat.completions.create


class Bot:
    def __init__(self):
        self.create = make_create()

    def ask(self, q):
        return self.create(model="m", messages=[{"role": "user", "content": q}])


def one(q):
    return complete(model="m", messages=[{"role": "user", "content": "One: " + q}])


async def two(q):
    return await acompletion(model="m", messages=[{"role": "user", "content": "Two"}])
"""
    found = PythonPromptParser().parse_string(src, "bot.py")
    assert [(d.api_type, d.function_name) for d in found] == [
        ("openai", "ask"),
        ("litellm", "one"),
        ("litellm", "two"),
    ]


def test_helper_that_builds_the_messages_is_followed():
    src = """
from openai import OpenAI

client = OpenAI()


def build(q):
    return [{"role": "system", "content": "Be brief."}, {"role": "user", "content": q}]


def ask(q):
    return client.chat.completions.create(model="m", messages=build(q))
"""
    (d,) = PythonPromptParser().parse_string(src, "a.py")
    assert "Be brief." in d.hash_input


def test_unrelated_self_calls_are_not_llm_calls():
    src = """
import litellm


class Store:
    def __init__(self):
        self.save = print

    def run(self, x):
        self.save(messages=[x])
        self.helper(messages=[x])
"""
    assert PythonPromptParser().parse_string(src, "s.py") == []


def test_scan_reports_files_that_import_an_sdk_with_no_call_found(tmp_path):
    (tmp_path / "client.py").write_text("from openai import OpenAI\n\nclient = OpenAI()\n")
    (tmp_path / "types_only.py").write_text("from openai.types.chat import ChatCompletion\n")
    (tmp_path / "app.py").write_text(
        "from client import client\n\n"
        "def ask(q):\n"
        "    return client.chat.completions.create(model='m', messages=[{'role': 'user', 'content': q}])\n"
    )
    (tmp_path / "plain.py").write_text("print('hi')\n")
    (tmp_path / "web.ts").write_text(
        'import Anthropic from "@anthropic-ai/sdk";\nexport const client = new Anthropic();\n'
    )
    (tmp_path / "notes.ts").write_text('const s = "import x from \\"openai\\"";\n')
    result = scan(tmp_path)
    assert [a.id for a in result.artifacts if a.kind == "code"] == ["app.py#ask"]
    assert result.code_files == 6
    assert result.uncovered == [("client.py", "openai"), ("web.ts", "@anthropic-ai/sdk")]
