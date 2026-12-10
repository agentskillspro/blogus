"""How commands talk: one JSON envelope with --json, readable text otherwise.

Contract (documented at https://blogus.agentskillspro.com/docs/for-agents/):
  * stdout carries the result only; progress, banners and logs go to stderr
  * --json prints exactly one JSON document, success or failure
  * exit 0 ok, 1 findings (something to fix), 2 error (could not run), 130 interrupted
  * blogus never waits for input unless a person is at a terminal
"""

import functools
import json
import os
import sys
import traceback
from collections.abc import Callable

import click

from blogus.application.result import Finding, Result, error_envelope
from blogus.shared.exceptions import BlogusError

ISSUES = "https://github.com/agentskillspro/blogus/issues"


def interactive() -> bool:
    """Is a person at a terminal who can answer a question?"""
    ctx = click.get_current_context(silent=True)
    if ctx is not None and (ctx.find_root().obj or {}).get("no_input"):
        return False
    if os.environ.get("CI") or os.environ.get("BLOGUS_NO_INPUT"):
        return False
    try:
        return sys.stdin.isatty() and sys.stderr.isatty()
    except (AttributeError, ValueError):
        return False


class Out:
    def __init__(self, as_json: bool):
        self.json = as_json
        forced = os.environ.get("CLICOLOR_FORCE", "") not in ("", "0")
        self.color = not os.environ.get("NO_COLOR") and (forced or sys.stdout.isatty())

    def echo(self, text: str = "") -> None:
        click.echo(text, color=self.color)

    def note(self, text: str) -> None:
        click.echo(f"blogus: {text}", err=True, color=False)

    def style(self, text: str, **kw) -> str:
        return click.style(text, **kw) if self.color else text

    def dump(self, doc: dict) -> None:
        click.echo(json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False))

    def findings(self, result: Result) -> None:
        tag = {"error": ("error", "red"), "warning": ("warn", "yellow"), "info": ("info", "blue")}
        for f in result.sorted_findings():
            label, colour = tag.get(f.severity, (f.severity, None))
            where = f.path or ""
            if f.path and f.line:
                where += f":{f.line}"
            self.echo(f"{self.style(label, fg=colour, bold=True):5}  {f.code}  {where}".rstrip())
            self.echo(f"       {f.message}")
            if f.next:
                self.echo(f"       -> {f.next}")

    def next(self, result: Result) -> None:
        if result.next:
            self.echo("")
            self.echo("Next: " + "  |  ".join(result.next))


def github_annotations(result: Result) -> None:
    """GitHub Actions workflow commands plus a job summary."""
    for f in result.sorted_findings():
        level = {"error": "error", "warning": "warning"}.get(f.severity, "notice")
        props = []
        if f.path:
            props.append(f"file={_escape_property(f.path)}")
        if f.line:
            props.append(f"line={f.line}")
        props.append(f"title={_escape_property('blogus ' + f.code)}")
        message = f.message + (f" (next: {f.next})" if f.next else "")
        click.echo(f"::{level} {','.join(props)}::{_escape(message)}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(markdown_summary(result))


def _escape_property(text: str) -> str:
    """Workflow-command property values: a file name must not end the command."""
    return _escape(text).replace(":", "%3A").replace(",", "%2C")


def _escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def markdown_summary(result: Result) -> str:
    errors = [f for f in result.findings if f.severity == "error"]
    if result.command == "verify":
        checked = result.data.get("checked", 0)
        head = (
            f"### blogus: {checked} locked prompt(s) unchanged\n"
            if not errors
            else f"### blogus: {len(errors)} prompt change(s) not in prompts.lock\n"
        )
    else:
        head = f"### blogus {result.command}: {len(errors)} error(s)\n"
    lines = [head]
    if result.findings:
        lines.append("\n| | Code | Path | Message |\n|---|---|---|---|\n")
        for f in result.sorted_findings():
            lines.append(f"| {f.severity} | `{f.code}` | `{f.path or ''}` | {f.message} |\n")
    if errors:
        lines.append(
            "\nIf the changes are intended, review them with `blogus diff`, then run `blogus lock` "
            "and commit `.blogus/prompts.lock`.\n"
        )
    return "".join(lines) + "\n"


def read_stdin(what: str) -> str:
    """Read all of stdin for an explicit '-' argument; never wait on a terminal."""
    from blogus.shared.exceptions import InvalidInput

    ctx = click.get_current_context(silent=True)
    flag = ctx is not None and (ctx.find_root().obj or {}).get("no_input")
    if flag or os.environ.get("CI") or os.environ.get("BLOGUS_NO_INPUT"):
        raise InvalidInput(
            f"{what} - would read standard input, which --no-input (or CI / BLOGUS_NO_INPUT) forbids; "
            "pass a file path or the value instead",
            next=["drop --no-input, or use a file path"],
        )
    stream = sys.stdin
    try:
        is_tty = stream is None or stream.isatty()
    except (AttributeError, ValueError):
        is_tty = True
    if is_tty:
        raise InvalidInput(
            f"{what} '-' reads standard input, which is a terminal here; pipe the content in",
            next=[f"echo '...' | blogus ... {what} -"],
        )
    return stream.read()


def json_option(fn):
    return click.option(
        "--json", "as_json", is_flag=True, help="Print one JSON document (for scripts and agents)."
    )(fn)


def path_option(fn):
    return click.option(
        "--path",
        "-p",
        type=click.Path(file_okay=False, path_type=str),
        default=None,
        help="Project directory (default: nearest folder with .blogus/, else the git root).",
    )(fn)


def run(name: str, render: Callable[[Result, Out], None] | None = None, fmt_option: bool = False):
    """Wrap a command body that returns a Result: rendering, errors, exit codes."""

    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, as_json: bool = False, **kwargs):
            ctx = click.get_current_context()
            root_obj = ctx.find_root().obj or {}
            fmt = kwargs.pop("fmt", None) if fmt_option else None
            as_json = as_json or root_obj.get("json", False) or fmt == "json"
            out = Out(as_json)
            try:
                result = fn(*args, out=out, **kwargs)
            except BlogusError as e:
                emit_error(out, name, e.to_dict())
                ctx.exit(2)
            except (KeyboardInterrupt, click.exceptions.Abort):
                if out.json:
                    out.dump(
                        error_envelope(
                            name,
                            {
                                "code": "interrupted",
                                "message": "interrupted",
                                "next": ["run it again"],
                            },
                        )
                    )
                else:
                    out.note("interrupted")
                ctx.exit(130)
            except click.exceptions.Exit:
                raise
            except Exception as e:  # pragma: no cover - last resort
                if root_obj.get("verbose", 0) >= 2:
                    traceback.print_exc()
                emit_error(
                    out,
                    name,
                    {
                        "code": "internal",
                        "message": f"{type(e).__name__}: {e}",
                        "next": ["blogus -vv " + name + " to see the traceback", ISSUES],
                    },
                )
                ctx.exit(2)
            # --json wins over --format: one JSON document is the contract.
            if out.json:
                out.dump(result.envelope())
            elif fmt == "github":
                github_annotations(result)
            else:
                if render:
                    render(result, out)
                out.findings(result)
                out.next(result)
            ctx.exit(result.exit_code)

        return wrapper

    return deco


def emit_error(out: Out, command: str, error: dict) -> None:
    if out.json:
        out.dump(error_envelope(command, error))
        return
    click.echo(f"blogus {command}: error: {error['message']}", err=True)
    for step in error.get("next", []):
        click.echo(f"  -> {step}", err=True)


__all__ = [
    "Finding",
    "Out",
    "Result",
    "interactive",
    "json_option",
    "path_option",
    "run",
    "emit_error",
]
