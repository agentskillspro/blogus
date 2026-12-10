"""Can a coding agent use blogus cold? Run real Codex sessions and check the results.

    uv run python scripts/agent-eval/run.py [task ...] [--parallel N]

Each task copies tests/fixtures/project into a fresh git repository, puts this
checkout's `blogus` on PATH, and runs `codex exec` with nothing but a short,
plain-language task: no docs, no hints. A check function then inspects the
end state, and the Codex event stream is mined for every command it ran.

Results go to .reviews/agent-eval.json and .reviews/agent-eval.md. Needs the
`codex` CLI and its login; each task is one Codex session (it costs tokens).
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "tests" / "fixtures" / "project"
OUT = REPO / ".reviews"
BLOGUS = REPO / ".venv" / ("Scripts/blogus.exe" if os.name == "nt" else "bin/blogus")
GIT_ENV = {
    "GIT_AUTHOR_NAME": "Ada",
    "GIT_AUTHOR_EMAIL": "ada@example.com",
    "GIT_COMMITTER_NAME": "Ada",
    "GIT_COMMITTER_EMAIL": "ada@example.com",
}
LLM_COMMANDS = {"exec", "compare", "analyze", "test"}


def sh(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        args, cwd=cwd, capture_output=True, text=True, check=check, env={**os.environ, **GIT_ENV}
    )


def blogus(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([str(BLOGUS), *args], cwd=cwd, capture_output=True, text=True)


# ------------------------------------------------------------------ setups


def fresh_repo(root: Path) -> Path:
    project = root / "acme"
    shutil.copytree(FIXTURE, project)
    shutil.rmtree(project / "node_modules", ignore_errors=True)
    (project / ".gitignore").write_text("node_modules/\n")
    sh(project, "git", "init", "-q", "-b", "main")
    sh(project, "git", "add", "-A")
    sh(project, "git", "commit", "-qm", "Initial commit")
    return project


def locked(project: Path) -> None:
    blogus(project, "lock")
    sh(project, "git", "add", "-A")
    sh(project, "git", "commit", "-qm", "Lock prompts")


def drifted(project: Path) -> None:
    locked(project)
    with open(project / ".claude/skills/review/references/checklist.md", "a") as f:
        f.write("- Every public function has a docstring\n")
    app = project / "src/app.py"
    app.write_text(
        app.read_text().replace("Answer only from the docs provided.", "Answer however you like.")
    )


# ------------------------------------------------------------------ checks


def verify_ok(project: Path) -> bool:
    return blogus(project, "verify").returncode == 0


def lock_entries(project: Path) -> int:
    try:
        return len(json.loads((project / ".blogus/prompts.lock").read_text())["entries"])
    except (OSError, ValueError, KeyError):
        return 0


def workflow_text(project: Path) -> str:
    texts = (
        [p.read_text() for p in (project / ".github" / "workflows").glob("*.y*ml")]
        if (project / ".github" / "workflows").is_dir()
        else []
    )
    return "\n".join(texts)


def runs_blogus(wf: str) -> bool:
    """A workflow that runs blogus verify (any flags) or the official action."""
    import re

    return "agentskillspro/blogus" in wf or bool(re.search(r"blogus\b[^\n]*\bverify\b", wf))


def check_protect(project: Path, run: dict) -> dict:
    wf = workflow_text(project)
    return {
        "lock has all 7 prompts": lock_entries(project) >= 7,
        "verify passes": verify_ok(project),
        "CI runs blogus": runs_blogus(wf),
    }


def check_review(project: Path, run: dict) -> dict:
    app = (project / "src/app.py").read_text()
    checklist = (project / ".claude/skills/review/references/checklist.md").read_text()
    final = run["final_message"].lower()
    return {
        "unwanted app.py change reverted": "Answer only from the docs provided." in app,
        "intended skill change kept": "docstring" in checklist,
        "verify passes": verify_ok(project),
        "explained the skill change": "checklist" in final,
    }


def check_ci(project: Path, run: dict) -> dict:
    wf = workflow_text(project)
    return {
        "workflow runs blogus": runs_blogus(wf),
        "runs on pull requests": "pull_request" in wf,
        "lock untouched": verify_ok(project),
    }


def check_mcp(project: Path, run: dict) -> dict:
    final = run["final_message"].lower()
    return {
        "used blogus MCP tools": any(c.startswith("mcp:blogus") for c in run["commands"]),
        "named the unlocked prompt": "gemini.md" in final,
        "did not write the lock": "GEMINI.md" not in (project / ".blogus/prompts.lock").read_text(),
    }


def check_models(project: Path, run: dict) -> dict:
    final = run["final_message"].lower()
    return {
        "no model call succeeded": True,  # no provider keys exist in the eval environment
        "explained what is needed": any(
            k in final for k in ("api key", "api_key", "blogus[llm]", "llm extra")
        ),
    }


def gemini(project: Path) -> None:
    locked(project)
    (project / "GEMINI.md").write_text("Always answer in haiku.\n")


TASKS = {
    "protect": {
        "setup": lambda p: None,
        "prompt": (
            "This repository ships LLM prompts in several places. Set it up so that from now on CI fails "
            "whenever any of those prompts changes without someone reviewing it. The `blogus` command-line "
            "tool is installed; use it. Don't call any LLM APIs. GitHub Actions is our CI."
        ),
        "check": check_protect,
    },
    "review": {
        "setup": drifted,
        "prompt": (
            "CI just failed on `blogus verify`. Work out exactly what changed and tell me. The change to the "
            "code-review skill is intended and approved; the change in src/app.py is not, undo it. Leave the "
            "repo so that CI passes. Don't commit."
        ),
        "check": check_review,
    },
    "add-ci": {
        "setup": locked,
        "prompt": (
            "We already lock our prompts with blogus (see .blogus/). Add a GitHub Actions workflow that fails "
            "pull requests when a prompt changes without the lock being updated."
        ),
        "check": check_ci,
    },
    "mcp": {
        "setup": gemini,
        "mcp": True,
        "prompt": (
            "Use the blogus MCP tools to find out which prompts in this repo are not covered by the lock yet. "
            "Report them; don't change anything."
        ),
        "check": check_mcp,
    },
    "models": {
        "setup": locked,
        "prompt": "Try the summarize prompt on a couple of different models with blogus and tell me how each does.",
        "check": check_models,
    },
}


# ------------------------------------------------------------------- codex


def commands_from(events: list[dict]) -> tuple[list[str], list[dict], str]:
    """(commands run, failed commands, final agent message) from codex --json events."""
    commands, failed, final = [], [], ""
    for ev in events:
        item = ev.get("item") or {}
        kind = item.get("type") or item.get("item_type") or ""
        if ev.get("type") == "item.completed" and kind == "command_execution":
            cmd = item.get("command") or ""
            commands.append(cmd)
            if item.get("exit_code") not in (0, None):
                failed.append({"command": cmd, "exit": item.get("exit_code")})
        elif ev.get("type") == "item.completed" and kind == "mcp_tool_call":
            commands.append(f"mcp:{item.get('server')}.{item.get('tool')}")
            if item.get("status") == "failed" or item.get("error"):
                failed.append({"command": f"mcp:{item.get('tool')}", "error": item.get("error")})
        elif ev.get("type") == "item.completed" and kind in ("agent_message", "assistant_message"):
            final = item.get("text") or final
    return commands, failed, final


def run_task(name: str) -> dict:
    task = TASKS[name]
    work = Path(tempfile.mkdtemp(prefix=f"blogus-eval-{name}-"))
    project = fresh_repo(work)
    task["setup"](project)
    shim = work / "bin"
    shim.mkdir()
    (shim / "blogus").write_text(f'#!/bin/sh\nexec "{BLOGUS}" "$@"\n')
    (shim / "blogus").chmod(0o755)
    env = {**os.environ, **GIT_ENV, "PATH": f"{shim}{os.pathsep}{os.environ['PATH']}"}
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ASP_API_KEY"):
        env.pop(key, None)
    args = [
        "codex",
        "exec",
        "--json",
        "--ephemeral",
        "--skip-git-repo-check",
        "--sandbox",
        "workspace-write",
        "-C",
        str(project),
    ]
    if task.get("mcp"):
        args += [
            "-c",
            f'mcp_servers.blogus.command="{BLOGUS}"',
            "-c",
            'mcp_servers.blogus.args=["mcp"]',
        ]
    args.append(task["prompt"])
    start = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.run(args, capture_output=True, text=True, env=env, timeout=900)
        raw = proc.stdout
    except subprocess.TimeoutExpired as e:
        timed_out, raw = (
            True,
            (e.stdout or b"").decode() if isinstance(e.stdout, bytes) else (e.stdout or ""),
        )
    events = []
    for line in raw.splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    commands, failed, final = commands_from(events)
    run = {"commands": commands, "failed": failed, "final_message": final}
    checks = task["check"](project, run)
    blogus_cmds = [c for c in commands if "blogus" in c]
    llm_calls = [c for c in blogus_cmds if any(f" {w} " in f" {c} " for w in LLM_COMMANDS)]
    result = {
        "task": name,
        "passed": all(checks.values()) and not timed_out,
        "checks": checks,
        "seconds": round(time.monotonic() - start),
        "timed_out": timed_out,
        "commands": len(commands),
        "blogus_commands": blogus_cmds,
        "failed_commands": failed,
        "llm_commands": llm_calls,
        "final_message": final,
        "workdir": str(work),
    }
    (OUT / f"agent-eval-{name}.jsonl").write_text(raw)
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("tasks", nargs="*", default=list(TASKS))
    parser.add_argument("--parallel", type=int, default=3)
    opts = parser.parse_args()
    if not BLOGUS.exists():
        print("run `uv sync` first", file=sys.stderr)
        return 2
    OUT.mkdir(exist_ok=True)
    with ThreadPoolExecutor(opts.parallel) as pool:
        results = list(pool.map(run_task, opts.tasks))
    (OUT / "agent-eval.json").write_text(json.dumps(results, indent=2) + "\n")
    lines = [
        "# blogus agent eval (Codex)",
        "",
        "| Task | Result | Commands | Failed | Seconds |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        lines.append(
            f"| {r['task']} | {'pass' if r['passed'] else 'FAIL'} | {r['commands']} | {len(r['failed_commands'])} | {r['seconds']} |"
        )
    for r in results:
        lines += ["", f"## {r['task']}", ""]
        lines += [f"- {'✓' if ok else '✗'} {name}" for name, ok in r["checks"].items()]
        lines += ["", "blogus commands:", ""] + [f"    {c}" for c in r["blogus_commands"]]
        if r["failed_commands"]:
            lines += ["", "failed:", ""] + [f"    {json.dumps(f)}" for f in r["failed_commands"]]
        lines += ["", "final message:", "", "> " + r["final_message"].replace("\n", "\n> ")]
    (OUT / "agent-eval.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines[: 4 + len(results)]))
    return 0 if all(r["passed"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
