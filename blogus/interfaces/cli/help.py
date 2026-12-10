"""`blogus --help`: commands grouped by what you are trying to do."""

import click

DOCS = "https://blogus.agentskillspro.com/docs/"

COMMAND_GROUPS = """\
See what you ship (offline):
  status     What blogus sees here and what to run next (the default)
  scan       Find prompts: .prompt files, skills, CLAUDE.md/AGENTS.md, LLM calls in code
  list       List .prompt files
  show       Show one prompt, skill, instruction file or LLM call, and its hash
  diff       What changed in locked prompts since the lock was committed
  history    Git history of a prompt or skill (--patch for diffs)
  render     Fill a .prompt file's {{variables}} without calling a model
  check      Find broken prompt files, skills without front matter, stale markers

Lock and fix (offline):
  init       Create .blogus/config.yaml (optional: lock does it too)
  new        Create a .prompt file
  lock       Record the hash of every prompt, skill and instruction file
  fix        Add @blogus markers above LLM calls in code
  config     Show settings and where each comes from

Gate in CI:
  verify     Fail if any prompt changed since it was locked

Use inside an agent:
  mcp        Serve blogus over MCP (claude mcp add blogus -- uvx blogus mcp)

Run with a model (sends the prompt to a provider; needs blogus[llm]):
  exec       Run a prompt
  compare    Run a prompt on several models side by side
  analyze    Score a prompt against its goal with a judge model
  test       Generate test cases for a prompt with a judge model

AgentSkillsPro (optional account):
  push       Upload prompts.lock history (hashes and metadata, never prompt text)
  login      Sign in
  logout     Forget the saved token
  whoami     Show who you are signed in as
"""

EPILOG = f"""\
Commands take --json (one JSON result on stdout) and exit 0 ok, 1 findings,
2 error. Run `blogus` with no arguments for a status summary.
In GitHub Actions use the official action:  - uses: agentskillspro/blogus@v0

Docs: {DOCS}"""


class BlogusGroup(click.Group):
    def format_commands(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        formatter.write("\n")
        for line in COMMAND_GROUPS.splitlines():
            formatter.write(line + "\n")

    def format_epilog(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        formatter.write("\n")
        for line in EPILOG.splitlines():
            formatter.write(line + "\n")

    def list_commands(self, ctx: click.Context) -> list[str]:
        return list(self.commands)
