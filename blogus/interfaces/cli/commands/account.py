"""Optional AgentSkillsPro account commands."""

import click

from blogus.application import account_ops
from blogus.application import operations as ops
from blogus.interfaces.cli.output import (
    Out,
    interactive,
    json_option,
    path_option,
    read_stdin,
    run,
)
from blogus.shared.exceptions import InvalidInput


def _render_login(r, out: Out) -> None:
    d = r.data
    who = d.get("email") or d.get("workspace_id") or "your workspace"
    out.echo(f"Signed in to {d['api_url']} as {who}. Token saved to {d['config_file']}")


@click.command("login")
@click.option(
    "--with-key",
    "api_key",
    metavar="KEY",
    help="Save an existing aspk_ API key instead of signing in. '-' reads it from "
    "standard input, which keeps it out of shell history and the process list.",
)
@click.option(
    "--wait", is_flag=True, help="Print the sign-in code and wait even without a terminal."
)
@json_option
@run("login", _render_login)
def login_cmd(api_key=None, wait=False, out=None):
    """Sign in to AgentSkillsPro (only needed for push and verify --against cloud).

    Opens a device sign-in: you approve a code in the browser. In CI, set
    ASP_API_KEY instead of logging in.
    """
    if api_key == "-":
        try:
            api_key = read_stdin("--with-key").strip()
        except InvalidInput as e:
            # In CI there is nothing to log in to: commands read ASP_API_KEY directly.
            e.next = ["set ASP_API_KEY instead; push and verify --against cloud read it", *e.next]
            raise
        if not api_key:
            raise InvalidInput(
                "--with-key - read an empty key from standard input",
                next=["printf '%s' \"$ASP_API_KEY\" | blogus login --with-key -"],
            )
    return account_ops.login(api_key, interactive(), wait, notify=out.note)


@click.command("logout")
@json_option
@run("logout", lambda r, out: out.echo("Signed out." if r.data["removed"] else "Not signed in."))
def logout_cmd(out=None):
    """Forget the saved AgentSkillsPro token on this machine."""
    return account_ops.logout()


def _render_whoami(r, out: Out) -> None:
    d = r.data
    if not d["signed_in"]:
        out.echo(f"Not signed in to {d['api_url']}.")
    else:
        out.echo(
            f"{d.get('email') or d.get('workspace_id')} on {d['api_url']} (token from {d['token_source']})"
        )


@click.command("whoami")
@json_option
@run("whoami", _render_whoami)
def whoami_cmd(out=None):
    """Show the signed-in AgentSkillsPro account."""
    return account_ops.whoami()


def _render_push(r, out: Out) -> None:
    d = r.data
    if "entries" not in d:
        return
    repo = d["repo"]
    target = f"{repo['remote']} ({repo['branch'] or 'detached'} @ {str(repo['commit'])[:7]})"
    if d["dry_run"]:
        out.echo(f"would push {d['entries']} entries for {target}; {d['uploads']}")
    else:
        out.echo(
            f"pushed {d['entries']} entries for {target}"
            + (f": {d['url']}" if d.get("url") else "")
        )


@click.command("push")
@click.option("--dry-run", is_flag=True, help="Show what would be sent; send nothing.")
@path_option
@json_option
@run("push", _render_push)
def push_cmd(dry_run=False, path=None, out=None):
    """Upload prompts.lock to AgentSkillsPro to keep lock history across repos and branches.

    Sends the lock (paths, hashes, names, line numbers; never prompt text), the repo's origin
    URL without credentials, branch and commit. Refuses if the lock does not
    match the project.
    """
    return account_ops.push(ops.project(path), dry_run)


COMMANDS = [push_cmd, login_cmd, logout_cmd, whoami_cmd]
