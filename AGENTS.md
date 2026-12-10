# Working on blogus

blogus is a Python CLI (click) that locks the prompts a repo ships. These
notes are for coding agents and humans changing this repository. To *use*
blogus from an agent, see `skills/blogus/SKILL.md`.

## Setup and checks

```sh
uv sync                          # Python 3.11+, installs the dev group
uv run pytest                    # all tests; no network, no provider keys needed
uv run ruff check . && uv run ruff format --check .
uv run blogus verify             # this repo locks its own prompts and skill
```

Run all three before you finish. If you change `skills/blogus/SKILL.md`,
`AGENTS.md` or `prompts/`, run `uv run blogus lock` and commit the lock.

## Layout

- `blogus/interfaces/cli/` - click commands; `output.py` owns the JSON envelope and exit codes, `help.py` the grouped help text
- `blogus/interfaces/mcp/server.py` - stdio MCP server; tools call the same operations as the CLI
- `blogus/application/operations.py` - every offline operation; returns a `Result`, never prints or prompts
- `blogus/application/llm_ops.py`, `account_ops.py` - model calls (blogus[llm]) and the optional AgentSkillsPro account
- `blogus/domain/services/` - `.prompt` parser, detection, `hashing.py` (lock hash rules), `lockfile.py`
- `blogus/infrastructure/` - file walker, git, code parsers, LiteLLM runner, AgentSkillsPro client
- `tests/fixtures/project/` - the sample project most tests copy; `tests/vectors/lock_hash.json` - frozen hash vectors

## Rules that keep blogus usable by agents

- stdout carries only the result. Logs, progress and banners go to stderr.
- Every command takes `--json` and prints exactly one envelope (`application/result.py`), also for usage errors and `--version`; `--json` wins over `--format`. `--help` text and the `mcp` protocol stream are the only exceptions. Exit `0` ok, `1` error findings, `2` error, `130` interrupted.
- Errors are `BlogusError` subclasses with a stable `code` and a `next` list naming what would help (built with `cfg.cmd(...)` so `--path` is kept and arguments are quoted); never leave `next` empty. Finding codes (`lock.changed`, ...) are stable: add new ones, don't rename.
- Nothing may prompt unless `interactive()` is true (a `-` argument reads piped input to EOF, which is the caller's choice). `fix` (which edits source files) needs `--yes` without a terminal; `init --force` and `new --force` overwrite only what they were asked to. `-` arguments read piped stdin, and refuse a terminal or `--no-input`/`CI`/`BLOGUS_NO_INPUT` (`read_stdin`). Deliberate waits: `login --wait` and `mcp`.
- Offline commands must not import litellm or httpx (`test_offline_commands_do_not_import_heavy_or_network_modules`).
- Never put prompt text in `prompts.lock` or in anything sent to AgentSkillsPro.
- `tests/vectors/lock_hash.json` is frozen: the AgentSkillsPro API checks the same vectors. `tests/vectors/code_hash.json` pins how LLM calls become hash input. Add cases; never change existing ones (a change to code extraction is a breaking change: CHANGELOG it).
- A new command must appear in `COMMAND_GROUPS` (a test enforces it) and in the docs site's CLI reference.

## Releases

Version lives only in `blogus/__init__.py`; `action.yml`'s `version` default
must match it (CI checks). Tag `vX.Y.Z` to release; see `.github/workflows/release.yml`.
