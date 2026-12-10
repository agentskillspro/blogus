# blogus

**Know the moment a prompt or agent skill your product depends on changes, and stop unreviewed changes reaching main.**

[![CI](https://github.com/agentskillspro/blogus/actions/workflows/ci.yml/badge.svg)](https://github.com/agentskillspro/blogus/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/blogus)](https://pypi.org/project/blogus/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

Prompts are code that nobody reviews. A one-line edit to a system prompt, a
SKILL.md reference file or AGENTS.md changes what your product does, and it
slips through review because it looks like docs. blogus finds the prompts a
repo ships, locks a hash of each, and fails CI when one changes without
someone signing off.

Run it in any repo. No account, no API key, no network:

```sh
uvx blogus
```

![blogus in a repo: one prompt file, one skill, three instruction files and two LLM calls found, none locked yet, and the next commands to run](https://raw.githubusercontent.com/agentskillspro/blogus/main/.github/assets/status.png)

## Install

```sh
uvx blogus                 # run without installing
uv tool install blogus     # or: pipx install blogus / pip install blogus
```

Python 3.11+. Commands that call a model (`exec`, `compare`, `analyze`,
`test`) need the extra: `uv tool install 'blogus[llm]'`.

## What do you need?

### "What prompts does this repo actually ship?"

```sh
blogus scan
```

You get each prompt blogus recognises, wherever it lives, with a content hash:

- `.prompt` files (YAML front matter plus a `{{variable}}` template)
- **Agent skills**: every `SKILL.md` directory, hashed together with its reference files and scripts
- **Agent instructions**: `CLAUDE.md`, `AGENTS.md`, `.cursor/rules`, `.github/copilot-instructions.md`, and more
- **LLM calls in code**: OpenAI, Anthropic and LiteLLM calls in Python; OpenAI, Anthropic, Vercel AI SDK and LangChain calls in JS/TS. In Python the hash covers every argument that carries the prompt (messages, system, input, ...), and names are followed within the file the way Python would resolve them (if a name could hold several values, all of them count); in JS/TS it covers the call's whole argument list plus the string constants it names. Prompts assembled at runtime from other modules are not, so for those use `.prompt` files and `load_prompt`.

In a git repo `.gitignore` is respected. `node_modules`, `.venv`/`venv`, `dist`, `build` and similar folders are always skipped. See [what blogus detects](https://blogus.agentskillspro.com/docs/detection/).

### "Stop silent prompt and skill edits reaching main"

```sh
blogus lock        # writes .blogus/prompts.lock; commit it
```

Then in CI:

```yaml
# .github/workflows/prompts.yml
on: pull_request
jobs:
  blogus:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: agentskillspro/blogus@v0
```

A pull request that changes a prompt without updating the lock fails, with
an annotation on each change and a job summary:

```text
$ blogus verify
2 change(s) since prompts.lock was written:

error  lock.changed  .claude/skills/review/SKILL.md
       code-review (.claude/skills/review/SKILL.md) changed since it was locked (changed: references/checklist.md)
       -> blogus diff .claude/skills/review/SKILL.md
error  lock.changed  src/app.py
       src/app.py#answer changed since it was locked
       -> blogus diff src/app.py#answer
```

Not on GitHub? `uvx blogus verify` exits 1 on any unlocked change. There's a
[pre-commit hook](https://blogus.agentskillspro.com/integrations/) too.

### "CI failed. What changed, exactly?"

```sh
blogus diff code-review
```

```text
== changed: .claude/skills/review/SKILL.md
   changed: references/checklist.md
diff --git a/.claude/skills/review/references/checklist.md b/.claude/skills/review/references/checklist.md
index da842ed..84ce03c 100644
--- a/.claude/skills/review/references/checklist.md
+++ b/.claude/skills/review/references/checklist.md
@@ -1,3 +1,4 @@
 - Inputs validated at trust boundaries
 - Errors handled, not swallowed
 - New behaviour has tests
+- Ship on Fridays
```

You see the change against the version that was last locked. If it's
intended, `blogus lock` and commit: the lock file diff is the sign-off. For
older changes, `blogus history <name> --patch`.

### "Let my coding agent check prompts itself"

Every command takes `--json` and prints one JSON document (only `--help` is
plain text); exit codes are `0` ok, `1` errors to fix (warnings alone don't
fail), `2` couldn't run, and errors name a command that helps. Nothing
prompts without a terminal: `fix` needs `--yes`, and `-` arguments only read
piped input.

```sh
claude mcp add blogus -- uvx blogus mcp      # Claude Code
codex mcp add blogus -- uvx blogus mcp       # Codex
```

The MCP tools (`blogus_status`, `blogus_verify`, `blogus_diff`, `blogus_lock`
and more) return the same JSON. To teach an agent the workflow, copy
[`skills/blogus/SKILL.md`](skills/blogus/SKILL.md) into `.claude/skills/blogus/`.

### "Load prompts in my app, and refuse ones nobody locked"

```python
from blogus import load_prompt

messages = load_prompt("summarize", text=article, verify=True)
```

`verify=True` raises if `prompts/summarize.prompt` doesn't match the lock, so
a hot-fixed prompt can't reach production unreviewed.

### "Try a prompt on another model before switching"

```sh
blogus compare summarize -m anthropic/claude-sonnet-5-5 -m openai/gpt-5 --var text="$(cat notes.txt)"
```

`exec`, `compare`, `analyze` (score a prompt against its goal) and `test`
(generate test inputs) send the prompt to the model's provider through
LiteLLM, and say so on stderr before they do. Keys come from the usual
environment variables (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, ...).

### "See prompt history across repos and branches" (optional account)

```sh
blogus login
blogus push                     # uploads prompts.lock: hashes and paths, never prompt text
blogus verify --against cloud   # does this checkout match what was pushed?
```

[AgentSkillsPro](https://www.agentskillspro.com) keeps each pushed lock per
repo and branch. Everything else works without an account. In CI, set
`ASP_API_KEY` instead of logging in.

## Docs

- [Getting started](https://blogus.agentskillspro.com/docs/getting-started/)
- [CLI reference](https://blogus.agentskillspro.com/docs/cli-reference/)
- [The lock file](https://blogus.agentskillspro.com/docs/lockfile/): format and hashing rules
- [For agents](https://blogus.agentskillspro.com/docs/for-agents/): JSON envelope, exit codes, finding codes
- [CI](https://blogus.agentskillspro.com/docs/ci/) and [integrations](https://blogus.agentskillspro.com/integrations/)
- [Upgrading from 0.3](https://blogus.agentskillspro.com/docs/migrating/)

## Development

```sh
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

See [AGENTS.md](AGENTS.md) for the layout and the rules that keep blogus
usable by agents, and [CONTRIBUTING.md](CONTRIBUTING.md).

---

blogus is part of [AgentSkillsPro](https://www.agentskillspro.com), alongside:

- [pruf](https://pruf.agentskillspro.com): does my skill fire?
- [kungfu](https://kungfu.agentskillspro.com): is my skill safe?
- [serum](https://serum.agentskillspro.com): which model should run it?

MIT licensed.
