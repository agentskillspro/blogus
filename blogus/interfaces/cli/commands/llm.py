"""Commands that send a prompt to a model provider (needs blogus[llm])."""

import click

from blogus.application import llm_ops
from blogus.application import operations as ops
from blogus.interfaces.cli.output import Out, json_option, path_option, run


def _render_exec(r, out: Out) -> None:
    d = r.data
    out.echo(d["text"])
    usage = d.get("usage") or {}
    out.note(
        f"{d['model']}  {d['duration_s']}s  in {usage.get('input_tokens')} / out {usage.get('output_tokens')} tokens"
    )


@click.command("exec")
@click.argument("name")
@click.option(
    "--var", "pairs", multiple=True, metavar="NAME=VALUE", help="A variable value (repeatable)."
)
@click.option(
    "--vars-json", metavar="FILE", help="Variables from a JSON object file ('-' for stdin)."
)
@click.option(
    "--model", "-m", help="Model (default: the prompt's, then BLOGUS_MODEL, then config)."
)
@click.option("--temperature", type=float)
@click.option("--max-tokens", type=int)
@click.option(
    "--dry-run", is_flag=True, help="Render only; don't call the model (same as `blogus render`)."
)
@path_option
@json_option
@run("exec", _render_exec)
def exec_cmd(
    name,
    pairs=(),
    vars_json=None,
    model=None,
    temperature=None,
    max_tokens=None,
    dry_run=False,
    path=None,
    out=None,
):
    """Run a .prompt file against a model and print the response.

    Sends the rendered prompt to the model's provider.
    """
    from blogus.interfaces.cli.main import read_vars

    cfg = ops.project(path)
    values = read_vars(pairs, vars_json)
    if dry_run:
        result = ops.render(cfg, name, values)
        result.command = "exec"
        result.data = {
            **result.data,
            "text": result.data["text"],
            "model": "(dry run)",
            "duration_s": 0,
            "sent_to_provider": None,
        }
        return result
    return llm_ops.exec_prompt(cfg, name, values, model, temperature, max_tokens, notify=out.note)


def _render_compare(r, out: Out) -> None:
    for item in r.data["results"]:
        out.echo(out.style(f"== {item['model']}", bold=True))
        if item.get("error"):
            out.echo(f"error: {item['error']}")
        else:
            out.echo(item["text"].rstrip())
            out.note(
                f"{item['model']}: {item['duration_s']}s, {item['usage'].get('output_tokens')} output tokens"
            )
        out.echo("")


@click.command("compare")
@click.argument("name")
@click.option(
    "--model",
    "-m",
    "models",
    multiple=True,
    required=True,
    help="A model to run (repeat, at least 2).",
)
@click.option(
    "--var", "pairs", multiple=True, metavar="NAME=VALUE", help="A variable value (repeatable)."
)
@click.option(
    "--vars-json", metavar="FILE", help="Variables from a JSON object file ('-' for stdin)."
)
@path_option
@json_option
@run("compare", _render_compare)
def compare_cmd(name, models=(), pairs=(), vars_json=None, path=None, out=None):
    """Run a prompt on several models and show the answers side by side."""
    from blogus.interfaces.cli.main import read_vars

    return llm_ops.compare(
        ops.project(path), name, read_vars(pairs, vars_json), list(models), notify=out.note
    )


def _render_analyze(r, out: Out) -> None:
    d = r.data
    out.echo(f"goal             {d['goal']}")
    out.echo(f"goal alignment   {d['goal_alignment']}/10")
    out.echo(f"effectiveness    {d['effectiveness']}/10")
    for title, key in (("Issues", "issues"), ("Suggestions", "suggestions")):
        if d.get(key):
            out.echo("")
            out.echo(title)
            for item in d[key]:
                out.echo(f"  - {item}")


@click.command("analyze")
@click.argument("name")
@click.option("--judge", help="Judge model (default: BLOGUS_JUDGE_MODEL, then config).")
@click.option("--goal", help="What the prompt should achieve (default: its `goal`, else inferred).")
@path_option
@json_option
@run("analyze", _render_analyze)
def analyze_cmd(name, judge=None, goal=None, path=None, out=None):
    """Score a prompt against its goal and suggest fixes, using a judge model."""
    return llm_ops.analyze(ops.project(path), name, judge, goal, notify=out.note)


def _render_test(r, out: Out) -> None:
    for i, case in enumerate(r.data["cases"], 1):
        out.echo(
            out.style(f"Case {i}", bold=True) + (f"  ({case['why']})" if case.get("why") else "")
        )
        for k, v in case["inputs"].items():
            out.echo(f"  {k} = {v}")
        out.echo(f"  expect: {case['expected']}")
        out.echo("")


@click.command("test")
@click.argument("name")
@click.option(
    "--judge", help="Model that writes the cases (default: BLOGUS_JUDGE_MODEL, then config)."
)
@click.option("--goal", help="What the prompt should achieve (default: its `goal`, else inferred).")
@click.option("-n", "count", default=3, show_default=True, help="How many cases.")
@path_option
@json_option
@run("test", _render_test)
def test_cmd(name, judge=None, goal=None, count=3, path=None, out=None):
    """Generate test inputs and expected behaviour for a prompt, using a judge model."""
    return llm_ops.generate_tests(ops.project(path), name, judge, goal, count, notify=out.note)


COMMANDS = [exec_cmd, compare_cmd, analyze_cmd, test_cmd]
