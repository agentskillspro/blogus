"""The blogus command line."""

import json
import sys

import click

from blogus import __version__
from blogus.application import operations as ops
from blogus.application.result import Result, error_envelope
from blogus.config import KINDS
from blogus.interfaces.cli.help import BlogusGroup
from blogus.interfaces.cli.output import Out, interactive, json_option, path_option, read_stdin, run
from blogus.shared.exceptions import InvalidInput, NeedsConfirmation
from blogus.shared.logging import setup_logging


@click.group(cls=BlogusGroup, invoke_without_command=True)
@click.option(
    "--json", "as_json", is_flag=True, help="Print one JSON document (for scripts and agents)."
)
@click.option(
    "--no-input", is_flag=True, help="Never wait for input (also: CI or BLOGUS_NO_INPUT set)."
)
@click.option("-v", "--verbose", count=True, help="Log more on stderr (-vv for debug).")
@click.version_option(__version__, prog_name="blogus")
@click.pass_context
def cli(ctx: click.Context, as_json: bool, no_input: bool, verbose: int):
    """blogus: catch prompt and agent-skill changes in CI.

    It finds every prompt a repo ships (.prompt files, SKILL.md skills,
    CLAUDE.md/AGENTS.md and LLM calls in code), locks their hashes in
    .blogus/prompts.lock, and fails CI when one changes without review.
    """
    ctx.obj = {"json": as_json, "no_input": no_input, "verbose": verbose}
    setup_logging(verbose)
    if ctx.invoked_subcommand is None:
        ctx.invoke(status_cmd)


# ------------------------------------------------------------- see what ships


def _render_status(r, out: Out) -> None:
    d = r.data
    c = d["artifacts"]
    out.echo(f"Project  {d['root']}")
    if d.get("discovery") == "filesystem":
        out.note("not a git repository: .gitignore is not applied (see scan.exclude)")
    out.echo(
        f"Found    {c['prompt-file']} prompt file(s), {c['skill']} skill(s), "
        f"{c['agent-instructions']} instruction file(s), {c['code']} LLM call(s) in code"
    )
    lock = d["lock"]
    if d.get("problems"):
        out.echo(f"Problems {d['problems']} (see blogus check)")
    if not lock["exists"]:
        out.echo("Lock     none yet: nothing is protected")
    else:
        drift = d["drift"] or {}
        total = sum(drift.values())
        state = (
            "all prompts match"
            if not total
            else f"{drift['changed']} changed, {drift['added']} new, {drift['removed']} removed since locked"
        )
        version = " (v1: run `blogus lock` to upgrade)" if lock.get("version") == 1 else ""
        out.echo(f"Lock     {lock['path']}, {lock['entries']} entries: {state}{version}")


@cli.command("status")
@path_option
@json_option
@run("status", _render_status)
def status_cmd(path=None, out=None):
    """What blogus sees here and what to run next."""
    return ops.status(ops.project(path))


def _render_scan(r, out: Out) -> None:
    arts = r.data["artifacts"]
    if r.data.get("discovery") == "filesystem":
        out.note("not a git repository: .gitignore is not applied (see scan.exclude)")
    if not arts:
        out.echo("No prompts found.")
        _render_coverage(r.data.get("coverage"), out)
        return
    width = max(len(a["kind"]) for a in arts)
    for a in arts:
        where = a["id"] + (f":{a['span']['start_line']}" if a.get("span") else "")
        extra = (
            a.get("name")
            if a.get("name") and a["kind"] != "code"
            else (a.get("api") or a.get("tool") or "")
        )
        out.echo(f"{a['kind']:<{width}}  {a['sha256'][:12]}  {where}  {extra}".rstrip())
    out.echo("")
    out.echo(", ".join(f"{n} {k}" for k, n in r.data["counts"].items()))
    _render_coverage(r.data.get("coverage"), out)


def _render_coverage(coverage: dict | None, out: Out) -> None:
    uncovered = (coverage or {}).get("uncovered") or []
    if not uncovered:
        return
    n = len(uncovered)
    out.echo("")
    out.echo(
        f"Coverage: {n} file(s) import an LLM SDK but blogus found no LLM call in them, "
        "so any prompts they send are not locked:"
    )
    for u in uncovered[:10]:
        out.echo(f"  {u['path']}  ({u['sdk']})")
    if n > 10:
        out.echo(f"  ... and {n - 10} more (see --json)")
    out.echo(
        "Calls made through a client or function from another module aren't followed. "
        "Move those prompts to .prompt files, or call the SDK in the file that builds the prompt."
    )


@cli.command("scan")
@path_option
@click.option(
    "--kind",
    "kinds",
    multiple=True,
    type=click.Choice(KINDS),
    help="Only these kinds (repeatable).",
)
@json_option
@run("scan", _render_scan)
def scan_cmd(path=None, kinds=(), out=None):
    """Find every prompt: .prompt files, skills, agent instruction files and LLM calls in code."""
    return ops.scan_op(ops.project(path), tuple(kinds) or None)


def _render_list(r, out: Out) -> None:
    prompts = r.data["prompts"]
    if not prompts:
        out.echo("No .prompt files.")
    for p in prompts:
        variables = ", ".join(p.get("variables") or [])
        out.echo(f"{p['name']:<24} {p['path']}" + (f"  vars: {variables}" if variables else ""))
        if p.get("description"):
            out.echo(f"{'':<24} {p['description']}")


@cli.command("list")
@path_option
@json_option
@run("list", _render_list)
def list_cmd(path=None, out=None):
    """List .prompt files with their variables."""
    return ops.list_prompts(ops.project(path))


def _render_show(r, out: Out) -> None:
    d = r.data
    lock = d["lock"]
    if not lock["locked"]:
        state = "not locked"
    elif lock["matches"] is None:
        state = "locked by a v1 lock"
    else:
        state = "matches the lock" if lock["matches"] else "CHANGED since locked"
    out.echo(f"{d['kind']}  {d['id']}")
    out.echo(f"sha256  {d['sha256']}  ({state})")
    if d.get("files"):
        out.echo("files   " + ", ".join(d["files"]))
    out.echo("")
    out.echo(d.get("content") or "")


@cli.command("show")
@click.argument("ref")
@path_option
@json_option
@run("show", _render_show)
def show_cmd(ref, path=None, out=None):
    """Show a prompt, skill, instruction file or LLM call.

    REF is a prompt or skill name, a path, or an id from `blogus scan`.
    """
    return ops.show(ops.project(path), ref)


def _render_diff(r, out: Out) -> None:
    d = r.data
    if d.get("note"):
        out.note(d["note"])
    if not d["changes"]:
        out.echo("No locked prompt has changed.")
    for c in d["changes"]:
        out.echo(out.style(f"== {c['status']}: {c['id']}", bold=True))
        for k, v in (c.get("files") or {}).items():
            if v:
                out.echo(f"   {k}: {', '.join(v)}")
        if c.get("untracked_files"):
            out.echo("   new, untracked: " + ", ".join(c["untracked_files"]))
        if c.get("patch"):
            out.echo(c["patch"].rstrip())
        out.echo("")


@cli.command("diff")
@click.argument("ref", required=False)
@path_option
@json_option
@run("diff", _render_diff)
def diff_cmd(ref=None, path=None, out=None):
    """What changed in locked prompts since prompts.lock was last committed.

    Compares the working tree with the commit that last changed
    .blogus/prompts.lock: the state someone reviewed and locked.
    """
    return ops.diff(ops.project(path), ref)


def _render_history(r, out: Out) -> None:
    commits = r.data["commits"]
    if not commits:
        out.echo(f"No git history for {r.data['path']}.")
    for c in commits:
        out.echo(f"{c['short_sha']}  {c['date'][:10]}  {c['author']:<18}  {c['subject']}")
        if c.get("patch"):
            out.echo(c["patch"])
            out.echo("")


@cli.command("history")
@click.argument("ref")
@click.option("--limit", "-n", default=20, show_default=True, help="Number of commits.")
@click.option("--patch", is_flag=True, help="Include each commit's diff.")
@path_option
@json_option
@run("history", _render_history)
def history_cmd(ref, limit=20, patch=False, path=None, out=None):
    """Git history of a prompt, skill or instruction file."""
    return ops.history(ops.project(path), ref, limit, patch)


def read_vars(pairs, vars_json) -> dict:
    values = ops.parse_vars(pairs)
    if vars_json:
        if vars_json == "-":
            raw = read_stdin("--vars-json")
        else:
            with open(vars_json, encoding="utf-8") as fh:
                raw = fh.read()
        try:
            loaded = json.loads(raw)
        except json.JSONDecodeError as e:
            raise InvalidInput(
                f"--vars-json is not valid JSON: {e}",
                next=["use --var NAME=VALUE instead of --vars-json"],
            ) from e
        if not isinstance(loaded, dict):
            raise InvalidInput(
                '--vars-json must be a JSON object like {"text": "..."}',
                next=["use --var NAME=VALUE instead of --vars-json"],
            )
        values = {**{k: str(v) for k, v in loaded.items()}, **values}
    return values


@cli.command("render")
@click.argument("name")
@click.option(
    "--var", "pairs", multiple=True, metavar="NAME=VALUE", help="A variable value (repeatable)."
)
@click.option(
    "--vars-json", metavar="FILE", help="Variables from a JSON object file ('-' for stdin)."
)
@path_option
@json_option
@run("render", lambda r, out: out.echo(r.data["text"]))
def render_cmd(name, pairs=(), vars_json=None, path=None, out=None):
    """Fill a .prompt file's {{variables}} and print it. No model is called."""
    return ops.render(ops.project(path), name, read_vars(pairs, vars_json))


def _render_check(r, out: Out) -> None:
    if not [f for f in r.findings if f.severity != "info"]:
        c = r.data["checked"]
        out.echo(f"ok  {sum(c.values())} prompt(s) checked")


@cli.command("check")
@click.option("--strict", is_flag=True, help="Treat warnings as errors.")
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["text", "json", "github"]),
    default="text",
    help="github: workflow annotations plus a job summary.",
)
@path_option
@json_option
@run("check", _render_check, fmt_option=True)
def check_cmd(strict=False, path=None, out=None):
    """Find broken .prompt files, skills without front matter and stale @blogus markers."""
    return ops.check(ops.project(path), strict)


# ----------------------------------------------------------- lock and fix


def _render_init(r, out: Out) -> None:
    d = r.data
    if d["already_initialized"] and not d["created"]:
        out.echo(f"Already set up in {d['root']}.")
    for f in d["created"]:
        out.echo(f"created  {f}")


@cli.command("init")
@click.option("--force", is_flag=True, help="Rewrite .blogus/config.yaml with defaults.")
@click.option("--examples", is_flag=True, help="Also add prompts/summarize.prompt.")
@path_option
@json_option
@run("init", _render_init)
def init_cmd(force=False, examples=False, path=None, out=None):
    """Create .blogus/config.yaml. Optional: `blogus lock` creates it too."""
    return ops.init(path, force, examples)


@cli.command("new")
@click.argument("name")
@click.option("--content", help="Prompt body ('-' reads stdin). Default: a system + user template.")
@click.option("--description", "-d", default="", help="One line on what the prompt is for.")
@click.option("--model", "-m", help="Model to record in the front matter (any LiteLLM id).")
@click.option(
    "--dir", "directory", default="prompts", show_default=True, help="Folder for the file."
)
@click.option("--force", is_flag=True, help="Overwrite an existing file.")
@path_option
@json_option
@run("new", lambda r, out: out.echo(f"created  {r.data['path']}"))
def new_cmd(
    name,
    content=None,
    description="",
    model=None,
    directory="prompts",
    force=False,
    path=None,
    out=None,
):
    """Create prompts/NAME.prompt."""
    if content == "-":
        content = read_stdin("--content")
    return ops.new_prompt(ops.project(path), name, content, description, model, directory, force)


def _render_lock(r, out: Out) -> None:
    d = r.data
    for c in d["changes"]:
        out.echo(f"{c['status']:<8} {c['id']}")
    if d["written"]:
        upgraded = " (upgraded from v1)" if d["upgraded_from_v1"] else ""
        out.echo(f"wrote {d['path']}: {d['entries']} entries{upgraded}")
    elif d["up_to_date"]:
        out.echo(f"{d['path']} is up to date ({d['entries']} entries)")
    else:
        out.echo(f"{d['path']} would change ({len(d['changes'])} change(s)); nothing written")


@cli.command("lock")
@click.option("--dry-run", is_flag=True, help="Show what would change; write nothing.")
@click.option(
    "--check", "check_only", is_flag=True, help="Exit 1 if the lock is out of date; write nothing."
)
@path_option
@json_option
@run("lock", _render_lock)
def lock_cmd(dry_run=False, check_only=False, path=None, out=None):
    """Record the hash of every prompt, skill and instruction file in .blogus/prompts.lock.

    Run it after reviewing prompt changes, then commit the lock file.
    """
    mode = "check" if check_only else "dry-run" if dry_run else "write"
    return ops.lock(ops.project(path), mode)


def _render_fix(r, out: Out, err: bool = False) -> None:
    def say(text: str) -> None:
        click.echo(text, err=True) if err else out.echo(text)

    for item in r.data["planned"]:
        skipped = f"  (skipped: {item['skipped']})" if item.get("skipped") else ""
        say(f"{item['action']:<6} {item['path']}:{item['line']}  {item['marker']}{skipped}")
    if not r.data["planned"]:
        say("Every LLM call already has an up-to-date marker.")
    elif r.data["applied"]:
        say(f"wrote {r.data['applied']} marker(s)")


@cli.command("fix")
@click.option("--dry-run", is_flag=True, help="Show the markers without writing.")
@click.option("--yes", "-y", is_flag=True, help="Write without asking.")
@path_option
@json_option
@run("fix", _render_fix)
def fix_cmd(dry_run=False, yes=False, path=None, out=None):
    """Add `@blogus:<name> sha256:<hash>` comments above LLM calls, and refresh stale ones.

    Markers give a call a stable name in the lock and show reviewers which
    calls carry prompts. This edits source files, so it asks first (or pass --yes).
    """
    cfg = ops.project(path)
    if dry_run:
        return ops.fix(cfg, apply=False)
    if not yes:
        plan = ops.fix(cfg, apply=False)
        if not plan.data["planned"]:
            return plan
        if not interactive():
            files = len({p["path"] for p in plan.data["planned"]})
            raise NeedsConfirmation(
                f"fix would edit {files} file(s); pass --yes to allow it (see the plan with --dry-run)",
                next=[cfg.cmd("fix", "--dry-run"), cfg.cmd("fix", "--yes")],
            )
        _render_fix(plan, out, err=True)
        if not click.confirm("Write these markers?", default=False, err=True):
            return plan
    return ops.fix(cfg, apply=True)


def _render_config(r, out: Out) -> None:
    d = r.data
    out.echo(f"project        {d['root']}" + ("" if d["initialized"] else "  (no .blogus/ yet)"))
    out.echo(f"model          {d['model']['value']}  ({d['model']['source']})")
    out.echo(f"judge          {d['judge']['value']}  ({d['judge']['source']})")
    out.echo(f"lock kinds     {', '.join(d['lock_kinds'])}")
    out.echo(f"scan exclude   {', '.join(d['scan_exclude']) or '(none; .gitignore applies)'}")
    out.echo(f"llm extra      {'installed' if d['llm_extra_installed'] else 'not installed'}")
    keys = [k for k, v in d["provider_keys"].items() if v]
    out.echo(f"provider keys  {', '.join(keys) or 'none set'}")
    acct = d["agentskillspro"]
    out.echo(f"account        {acct['api_url']}  token: {acct['token'] or 'none'}")


@cli.command("config")
@path_option
@json_option
@run("config", _render_config)
def config_cmd(path=None, out=None):
    """Show settings and where each value comes from."""
    return ops.config_op(ops.project(path))


# ---------------------------------------------------------------- gate in CI


def _render_verify(r, out: Out) -> None:
    d = r.data
    if "lock_version" in d:
        if not d["changes"]:
            out.echo(f"ok  {d['checked']} locked prompt(s) unchanged")
        else:
            out.echo(f"{len(d['changes'])} change(s) since prompts.lock was written:")
            out.echo("")
    elif "pushed_id" in d:
        out.echo(
            f"compared with the lock pushed for {d['remote']} ({d['branch']}) at {d.get('pushed_at')}"
        )


@cli.command("verify")
@click.option(
    "--against",
    type=click.Choice(["local", "cloud"]),
    default="local",
    show_default=True,
    help="cloud: compare with the lock last pushed for this repo and branch.",
)
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["text", "json", "github"]),
    default="text",
    help="github: workflow annotations plus a job summary.",
)
@path_option
@json_option
@run("verify", _render_verify, fmt_option=True)
def verify_cmd(against="local", path=None, out=None):
    """Fail (exit 1) if any prompt changed since it was locked.

    Checks every locked prompt file, skill, instruction file and LLM call,
    and reports new ones that are not locked yet. Run it in CI.

    \b
    GitHub Actions:  - uses: agentskillspro/blogus@v0
    Anywhere else:   uvx blogus verify   (exit 1 fails the job)
    """
    cfg = ops.project(path)
    if against == "cloud":
        from blogus.application import account_ops

        return account_ops.verify_cloud(cfg)
    return ops.verify(cfg)


def _register_optional_commands() -> None:
    from blogus.interfaces.cli.commands import account, llm, mcp

    for module in (mcp, llm, account):
        for command in module.COMMANDS:
            cli.add_command(command)


_register_optional_commands()


def main() -> None:
    """Entry point: like cli(), but usage errors honour --json too."""
    args = sys.argv[1:]
    wants_json = (
        "--json" in args
        or "--format=json" in args
        or any(a == "--format" and b == "json" for a, b in zip(args, args[1:], strict=False))
    )
    if wants_json and "--version" in args:
        doc = Result("version", {"version": __version__}).envelope()
        click.echo(json.dumps(doc, indent=2, sort_keys=True))
        sys.exit(0)
    try:
        rv = cli.main(args=args, prog_name="blogus", standalone_mode=False)
    except click.exceptions.Exit as e:
        sys.exit(e.exit_code)
    except click.exceptions.Abort:
        click.echo("blogus: interrupted", err=True)
        sys.exit(130)
    except click.ClickException as e:
        if wants_json:
            command = next((a for a in args if a in cli.commands), None)
            hint = f"blogus {command} --help" if command else "blogus --help"
            doc = error_envelope(
                command or "blogus",
                {"code": "usage", "message": e.format_message(), "next": [hint]},
            )
            click.echo(json.dumps(doc, indent=2, sort_keys=True))
        else:
            e.show()
        sys.exit(2)
    sys.exit(rv if isinstance(rv, int) else 0)


if __name__ == "__main__":
    main()
