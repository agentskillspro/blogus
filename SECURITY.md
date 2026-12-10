# Security

Report vulnerabilities privately through
[GitHub security advisories](https://github.com/agentskillspro/blogus/security/advisories/new),
not public issues. We reply within three working days.

## What blogus sends where

- `scan`, `lock`, `verify`, `diff`, `check`, `show`, `render`, `fix`, `mcp` and
  every other command not listed below run entirely on your machine.
- `exec`, `compare`, `analyze` and `test` send the rendered prompt to the model
  provider you choose (through LiteLLM), after printing which one on stderr.
- `push` sends `.blogus/prompts.lock` (file paths, content hashes, function
  names and line numbers; never prompt text), the repository's `origin` URL
  with any credentials removed, the branch and the commit to
  `api.agentskillspro.com`. `login`, `whoami` and `verify --against cloud`
  talk to the same API.

## Credentials

- The AgentSkillsPro token is stored in `<config dir>/agentskillspro/config.toml`,
  written with mode 0600 and shared with other AgentSkillsPro tools.
- A saved token is only sent to the API it was issued by; pointing
  `ASP_API_URL` elsewhere never sends it. `ASP_API_KEY` overrides it (CI).
- blogus only talks to the API over https (plain http only to localhost) and
  never follows redirects.
- Provider keys are read from the environment (and a project `.env` file, for
  model commands only) and are never written anywhere by blogus.

## What the lock does and doesn't protect

`blogus verify` proves the prompts in a checkout match the committed lock. It
does not stop someone with write access from editing a prompt and the lock in
the same commit: that change is visible in review as a lock file diff, which
is the point. Require review on `.blogus/prompts.lock` (CODEOWNERS) if you
want a specific person to approve prompt changes.
