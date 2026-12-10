---
name: blogus
description: Track the prompts a repo ships (.prompt files, SKILL.md skills, CLAUDE.md/AGENTS.md and other agent instructions, LLM calls in code) with the blogus CLI, and catch unreviewed changes to them. Use when the user asks what prompts or skills a project has, whether a prompt or skill changed, why `blogus verify` failed in CI, to lock or approve prompt changes, or to add prompt checks to CI.
---

# blogus

blogus finds the prompts in a repo, records a hash of each in
`.blogus/prompts.lock`, and reports anything that changed since. Run it
with your shell. If `blogus` isn't installed, use `uvx blogus` in its place.

## Ground rules

- Add `--json` when you will read the output (`--help` is plain text; `blogus mcp` is a JSON-RPC server). stdout is one JSON object:
  `{"ok", "data", "findings": [{"code","severity","path","message","next"}], "error", "next"}`.
- Exit codes: `0` ok, `1` error findings to act on (a changed prompt, a
  broken file; warnings alone exit 0), `2` blogus could not run (the `error`
  object says why and `next` says what to run), `130` interrupted. Exit 1 is a
  result, not a crash. Keep `--path` on follow-up commands if you used it.
- `exec`, `compare`, `analyze` and `test` send the prompt to a model provider
  (and cost money); `login`, `whoami`, `push` and `verify --against cloud`
  talk to AgentSkillsPro (push uploads paths, hashes, names and line numbers from the lock plus the repo URL, branch and commit; never prompt text).
  Ask the user before running any of them. Everything else is offline.
- `blogus lock` approves the current prompts. Only run it after the user has
  seen what changed and agreed. Never lock to make CI pass on its own.
- Show the user the command you ran and the lines that matter.

## What does this repo ship?

```sh
blogus --json            # status: counts, lock state, what to run next
blogus scan --json       # every prompt with its kind, path and sha256
```

Kinds: `prompt-file` (.prompt), `skill` (a SKILL.md directory, hashed with its
reference files), `agent-instructions` (CLAUDE.md, AGENTS.md, Cursor/Copilot
rules), `code` (an LLM API call; id `path#<marker name, else function, else api>`, with
`-2`, `-3` for repeats).

## Protect them

```sh
blogus lock              # writes .blogus/prompts.lock (and .blogus/config.yaml)
git add .blogus && git commit -m "Lock prompts"
```

Then gate CI with `blogus verify` (see below).

## `blogus verify` failed: what changed?

```sh
blogus verify --json     # findings: lock.changed, lock.unlocked (new), lock.removed
blogus diff --json       # the actual diff since the lock was committed
blogus diff <id> --json  # one prompt or skill
```

For a skill, `files.changed` names the exact files inside the skill. Summarize
each change for the user in a sentence. If they confirm the changes are
intended, run `blogus lock` and commit `.blogus/prompts.lock`. If not, restore
the changed files (for a skill, the paths in `files.changed`, relative to the
skill directory) with `git checkout -- <file>`, and run `blogus verify` again.

## Add it to CI

GitHub Actions:

```yaml
- uses: actions/checkout@v4
- uses: agentskillspro/blogus@v0
```

Anywhere else: `uvx blogus verify` (exit 1 fails the job). For annotations on
GitHub without the action: `uvx blogus verify --format github`.

## Other tasks

- Show one prompt: `blogus show <name|path|id> --json`
- Fill a .prompt file's variables without a model: `blogus render <name> --var text=... --json`
- Broken prompt files or skills without front matter: `blogus check --json`
- Name LLM calls in code with markers: `blogus fix --dry-run`, then `blogus fix --yes` if the user agrees
- Who changed a prompt and when: `blogus history <name> --json` (`--patch` for diffs)
- Settings and where they come from: `blogus config --json`

For skill quality (does it fire, is it valid), use pruf:
`npx -y @agentskillspro/pruf check <skill-dir>`.
