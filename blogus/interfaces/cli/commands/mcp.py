"""`blogus mcp`: serve blogus to agents over the Model Context Protocol."""

from pathlib import Path

import click


@click.command("mcp")
@click.option(
    "--path",
    "-p",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Project the tools act on by default (default: the current directory).",
)
@click.option(
    "--allow-llm", is_flag=True, help="Also offer blogus_exec, which sends prompts to a provider."
)
def mcp_cmd(path=None, allow_llm=False):
    """Serve blogus over MCP on stdin/stdout.

    \b
    Claude Code:  claude mcp add blogus -- uvx blogus mcp
    Codex:        codex mcp add blogus -- uvx blogus mcp
    """
    from blogus.interfaces.mcp.server import serve

    serve(path or Path.cwd(), allow_llm)


COMMANDS = [mcp_cmd]
