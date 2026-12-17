# Contributing to blogus

Thanks for helping. Bugs and ideas go in
[GitHub issues](https://github.com/agentskillspro/blogus/issues); security
problems go through [SECURITY.md](SECURITY.md) instead.

## Bug reports

Include the command, `blogus --version`, your OS and Python version, and the
output of the failing command with `--json` (remove anything private). A
minimal repo that reproduces the problem is the fastest route to a fix.

## Finding something to work on

Open work is on the [AgentSkillsPro roadmap board](https://github.com/orgs/agentskillspro/projects/1). Issues labelled `good first issue` are small and self-contained; `agent-ready` issues name the files and say exactly when the work is done (see [AGENTS.md](AGENTS.md)). Comment on an issue before you start so nobody duplicates the work.

Every PR gets a maintainer review, and contributors are credited in the release notes. See the [AgentSkillsPro call for contributors](https://github.com/agentskillspro/.github/discussions/3) and the [Open Source Mentorship Programme](https://github.com/agentskillspro/.github/discussions/2) if you would like more structured help. Questions go to [Q&A](https://github.com/agentskillspro/blogus/discussions/categories/q-a). Report security problems privately through the Security tab, "Report a vulnerability".

## Code

```sh
git clone https://github.com/agentskillspro/blogus && cd blogus
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run blogus verify
```

To run the dependency vulnerability and licence audit locally (covering core and the `llm` extra):

```sh
uv export --no-dev --all-extras --no-hashes --no-emit-project -o /tmp/audit-req.txt
uvx pip-audit -r /tmp/audit-req.txt --no-deps --disable-pip
uv venv /tmp/audit-venv && uv pip install --python /tmp/audit-venv --no-deps . && uv pip install --python /tmp/audit-venv -r /tmp/audit-req.txt
uvx pip-licenses --python /tmp/audit-venv/bin/python --format=markdown --fail-on="GPL;GPLv2;GPLv3;AGPL;AGPLv3;GNU General Public License;GNU Affero General Public License"
```

Known advisories that cannot be fixed yet are listed in `.github/pip-audit-ignore.txt` with their advisory ID and a one-line reason.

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

## Releasing

The version lives in `blogus/__init__.py`; `action.yml`'s `version` default
must match it. To release:

1. Give the version's `CHANGELOG.md` section a date: `## [0.4.0] - 2026-12-11`.
2. Optional dry run: run the Release workflow by hand (Actions, Release, Run
   workflow). It builds and tests the wheel and sdist, renders the Homebrew
   formula, PKGBUILD and conda recipe (`packaging/render.py`, the `manifests`
   artifact), test-installs them on macOS Homebrew, Arch and rattler-build,
   builds and runs the container image, and publishes nothing.
3. Tag `vX.Y.Z` on `main` and push the tag. The workflow repeats those tests,
   then publishes to PyPI, checks PyPI serves the same sdist, and only then
   updates the other channels.

| Channel | Where | Needs |
|---|---|---|
| PyPI (`uvx`, `pipx`, `pip`) | pypi.org/project/blogus | A trusted publisher on PyPI: repository `agentskillspro/blogus`, workflow `release.yml`, environment `pypi` |
| GitHub Release, action tag `v0` | this repository | Nothing (the workflow's token) |
| Container image | `ghcr.io/agentskillspro/blogus` | Nothing; after the first push, make the package public in the org's package settings |
| Homebrew | `agentskillspro/homebrew-tap`, `Formula/blogus.rb` | `PACKAGE_REPOS_TOKEN`: contents write on the tap |
| AUR | `aur.archlinux.org/packages/blogus` | `AUR_SSH_PRIVATE_KEY`: a key registered on an AUR account |
| conda-forge | `conda-forge/blogus-feedstock` | First release only: `CONDA_FORGE_TOKEN` (a token that can fork and open pull requests) opens the `conda-forge/staged-recipes` pull request; a maintainer answers the review. Later versions are picked up from PyPI by conda-forge's bot |

A job whose secret is missing prints a warning and skips; re-running the
workflow after adding it is safe. Pre-releases (`0.5.0rc1`) go to PyPI, the
GitHub Release and ghcr.io only.

By contributing you agree your work is released under the [MIT license](LICENSE).
