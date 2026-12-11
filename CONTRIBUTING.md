# Contributing to blogus

Thanks for helping. Bugs and ideas go in
[GitHub issues](https://github.com/agentskillspro/blogus/issues); security
problems go through [SECURITY.md](SECURITY.md) instead.

## Bug reports

Include the command, `blogus --version`, your OS and Python version, and the
output of the failing command with `--json` (remove anything private). A
minimal repo that reproduces the problem is the fastest route to a fix.

## Code

```sh
git clone https://github.com/agentskillspro/blogus && cd blogus
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run blogus verify
```

[AGENTS.md](AGENTS.md) describes the layout and the rules every change must
keep: stdout is the result only, `--json` prints one envelope, exit codes are
0/1/2, nothing waits for input without a terminal, and prompt text never goes
into the lock file or to the network.

Changes to `login`, `push`, `verify --against cloud` or the API client should
also pass the end-to-end check against a local AgentSkillsPro API (needs
docker, cargo and an API checkout):

```sh
uv run python scripts/asp-e2e/run.py --api-dir ../api-agentskillspro-com
```

Pull requests:

- One change per pull request, with tests. `uv run pytest` must pass with no
  network and no provider keys.
- New commands go in `COMMAND_GROUPS` (`blogus/interfaces/cli/help.py`) and the
  docs site's CLI reference.
- Finding and error codes are a public API: add new ones, don't rename.
- Changes to hashing must keep `tests/vectors/lock_hash.json` passing; add
  vectors for new cases, never edit existing ones.
- Add a line to `CHANGELOG.md` under the unreleased version.

By contributing you agree your work is released under the [MIT license](LICENSE).
