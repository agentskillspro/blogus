"""
Main CLI interface for Blogus.

Blogus is a prompt versioning and management system that uses
Git-native versioning for tracking prompt changes.

Commands:
- init: Initialize Blogus in a project
- prompts: Manage .prompt files (new, list, show, validate, history)
- exec: Execute a prompt with a model
- compare: Compare prompt execution across models
- render: Render a prompt template
- analyze: Analyze prompts in codebase
- status: Show project status
"""

import click
from pathlib import Path

from .commands.init import init_command, status_command
from .commands.prompts import prompts_group
from .commands.exec import exec_command, compare_command, render_command
from .commands.scan import (
    scan_command, check_command, fix_command,
    lock_command, verify_command
)
from ...shared.logging import setup_logging
from ... import __version__


@click.group()
@click.option("--verbose", "-v", count=True, help="More logging on stderr (-vv for debug)")
@click.version_option(version=__version__, prog_name="blogus")
def cli(verbose: int = 0):
    """blogus: know when a prompt or skill your product depends on changes."""
    setup_logging(verbose)


# Add command groups to main CLI
cli.add_command(init_command)          # blogus init
cli.add_command(status_command)        # blogus status
cli.add_command(prompts_group)         # blogus prompts <subcommand>
cli.add_command(exec_command)          # blogus exec
cli.add_command(compare_command)       # blogus compare
cli.add_command(render_command)        # blogus render
cli.add_command(scan_command)          # blogus scan
cli.add_command(check_command)         # blogus check
cli.add_command(fix_command)           # blogus fix
cli.add_command(lock_command)          # blogus lock
cli.add_command(verify_command)        # blogus verify


# Create convenient aliases
@cli.command("new")
@click.argument("name", type=str)
@click.option("--description", "-d", type=str, default="", help="Prompt description")
@click.option("--model", "-m", type=str, default="gpt-4o", help="Default model")
@click.option("--category", "-c", type=str, default="general", help="Prompt category")
@click.option("--interactive", "-i", is_flag=True, help="Interactive mode")
@click.pass_context
def new_alias(ctx, name, description, model, category, interactive):
    """Alias for 'blogus prompts new' - Create a new prompt."""
    from .commands.prompts import new_prompt
    ctx.invoke(new_prompt, name=name, description=description, model=model,
               category=category, goal="", interactive=interactive)


@cli.command("list")
@click.option("--category", "-c", type=str, help="Filter by category")
@click.option("--verbose", "-v", is_flag=True, help="Show more details")
@click.pass_context
def list_alias(ctx, category, verbose):
    """Alias for 'blogus prompts list' - List all prompts."""
    from .commands.prompts import list_prompts
    ctx.invoke(list_prompts, category=category, verbose=verbose)


@cli.command("show")
@click.argument("name", type=str)
@click.option("--version", "-v", "version_num", type=int, help="Show specific version")
@click.option("--content", "-c", is_flag=True, help="Show full content")
@click.pass_context
def show_alias(ctx, name, version_num, content):
    """Alias for 'blogus prompts show' - Display prompt details."""
    from .commands.prompts import show_prompt
    ctx.invoke(show_prompt, name=name, version_num=version_num, content=content)


@cli.command("history")
@click.argument("name", type=str)
@click.option("--limit", "-n", type=int, default=20, help="Number of versions to show")
@click.pass_context
def history_alias(ctx, name, limit):
    """Alias for 'blogus prompts history' - Show version history."""
    from .commands.prompts import history_prompt
    ctx.invoke(history_prompt, name=name, limit=limit)


def main() -> None:
    cli()


if __name__ == "__main__":
    main()
