# Changelog

All notable changes to blogus. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and blogus uses [semantic versioning](https://semver.org/) (0.x: minor versions may break).

## [0.4.0] - unreleased

blogus joins [AgentSkillsPro](https://www.agentskillspro.com) and now answers one
question: did any prompt this repo ships change without review?

### Added

- Detect OpenAI `responses.parse` and `responses.stream` in Python and JS/TS.
  Run `blogus lock` to record these newly detected calls.
- Python LLM calls made through an alias or wrapper in the same file are
  detected: the callee is followed through names, `self.<attr>` assignments,
  `@property` methods and same-file function returns to a known SDK function
  (`self.completion(...)` where `completion` returns `litellm.completion`).
  Run `blogus lock` to record these newly detected calls.
- `scan` reports coverage gaps: files that import an LLM SDK (Python or
  JS/TS) but had no call blogus could find are listed after the results and
  under `data.coverage` in `--json`, so a partial lock no longer looks complete.
- `scan`, `lock` and `verify` cover agent skills (every `SKILL.md` directory,
  hashed with its reference files), agent instruction files (`CLAUDE.md`,
  `AGENTS.md`, Cursor, Copilot, Windsurf and Cline rules) and LLM calls in
  code, as well as `.prompt` files.
- Python LangChain chat model calls (`.invoke`, `.ainvoke`, `.stream` and
  `.astream` with a message list) are detected and hashed, matching JS/TS;
  dict-argument runnable chain calls are not matched.
- `blogus diff [ref]`: what changed since `prompts.lock` was last committed.
- `blogus` with no arguments prints a status summary and what to run next.
- **Code hashes changed.** A call's hash now covers its prompt-bearing
  arguments as structured data (Python, names resolved conservatively) or its
  whole normalized argument list (JS/TS). `tests/vectors/code_hash.json` pins
  the format; a future change to it will be called out here and needs a
  `blogus lock` after review. The lock's `generator` records the blogus
  version and the code-extraction version (`blogus/0.4.0 code/1`).
- `--json` on every command: one envelope on stdout with stable finding codes
  and a `next` list (`--help` stays plain text; `mcp` speaks JSON-RPC). Exit
  codes: 0 ok, 1 error findings, 2 error, 130 interrupted.
- `blogus mcp`: an MCP server for Claude Code, Codex and other agents.
- `skills/blogus/SKILL.md`, a GitHub Action (`agentskillspro/blogus@v0`, listed
  on GitHub Marketplace as "blogus verify") and a pre-commit hook.
- `verify --format github` (annotations plus job summary) and `lock --check`.
- `blogus.load_prompt(name, verify=True, **vars)` for application code.
- Optional AgentSkillsPro account: `login`, `logout`, `whoami`, `push` (lock
  history: paths, hashes, names and line numbers from the lock plus repo,
  branch and commit; never prompt text) and `verify --against cloud`.
  `login --with-key -` reads an existing key from stdin.
- `blogus config` shows each setting and where it came from.
- Install with Homebrew (`agentskillspro/tap/blogus`), from the AUR (`blogus`)
  or as a container (`ghcr.io/agentskillspro/blogus`), besides PyPI.
- CI dependency vulnerability (`pip-audit`) and licence (`pip-licenses`) audit job over core and `llm` extras, `.github/pip-audit-ignore.txt`, and `.github/dependabot.yml` for `pip`, `github-actions`, and `docker`.

### Changed

- Python files with syntax errors now use the same provider call names as
  parsed files, including streaming, structured outputs and LiteLLM calls.
  Newly detected calls can bring previously missed files into the lock.

- **Lock format v2.** Full SHA-256 of each file's content, no git commit or
  version fields, so `blogus lock` is idempotent. Version 1 locks still
  verify (with a `lock.v1` warning) until the next `blogus lock` upgrades them.
- The `prompts` subcommands are now top-level: `blogus list`, `show`, `new`,
  `history` (`prompts diff` became `history --patch`; `prompts validate`
  became `check`).
- `fix` asks before editing files and needs `--yes` without a terminal. It adds
  `@blogus:<name> sha256:<hash>` markers (it never rewrote code into
  `load_prompt` calls) and refreshes stale ones. 0.3 markers (16-hex body
  hashes) are reported as `marker.outdated`; `blogus fix --yes` updates them.
- One default model, `anthropic/claude-sonnet-5-5`, overridable per prompt,
  per project (`.blogus/config.yaml`), per environment (`BLOGUS_MODEL`,
  `BLOGUS_JUDGE_MODEL`) and per call. `.blogus/config.yaml` is now read.
- Model calls need the `blogus[llm]` extra and check the provider's API key
  before sending anything. `login`, `whoami`, `push` and `verify --against cloud`
  talk to AgentSkillsPro; every other command is offline and starts fast.
- Logs go to stderr. Python 3.11+.
- Code detection matches real SDK call shapes only: no more false positives
  from `objects.create(...)` or any function named `completion`; each JS call
  is reported once and call-like text in comments is ignored. A call's hash
  covers its prompt-bearing arguments as structured data, with names
  resolved conservatively. Where extraction can't be trusted (a file that
  doesn't parse, call-like text inside strings, extreme sizes) the whole file
  is hashed instead (`code.whole-file`).

### Removed

- The deployment registry (`register`, `list`/`show` deployments, traffic
  routing, rollback), the FastAPI web UI and `blogus-web`, the Vue app, the
  SQLite/Postgres store, OpenTelemetry, semantic-similarity comparison and the
  MkDocs site. Docs now live at https://blogus.agentskillspro.com.
- `execute` (use `exec`) and `config-show` (use `config`).

### Upgrading from 0.3

1. `uv tool upgrade blogus` (or `pip install -U blogus`).
2. `blogus verify`: your v1 lock still works.
3. `blogus lock` and commit `.blogus/prompts.lock`. It now also covers skills,
   agent instructions and LLM calls in code; review the additions.
4. If you use markers: `blogus fix --yes`, then `blogus lock` again.

## [0.3.0]

Git-native `.prompt` files, `scan`/`check`/`fix`/`lock`/`verify`, a deployment
registry and a web UI.
