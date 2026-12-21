"""What blogus does, independent of how it is asked (CLI, --json or MCP).

Each operation takes a project Config and returns a Result. Operations never
prompt, never print and only write files when the caller asked them to.
"""

import importlib.util
import os
import re
import shlex
from pathlib import Path

from blogus.application.result import Finding, Result
from blogus.config import (
    BLOGUS_DIR,
    CONFIG_FILE,
    CONFIG_TEMPLATE,
    DEFAULT_MODEL,
    KINDS,
    LOCK_FILE,
    Config,
    load_config,
    project_root,
)
from blogus.domain.services import lockfile
from blogus.domain.services.detection_engine import (
    Artifact,
    MarkerInsertError,
    ScanResult,
    insert_marker,
    scan,
)
from blogus.domain.services.hashing import hash_matches
from blogus.domain.services.prompt_parser import (
    ModelConfig,
    PromptMetadata,
    PromptParser,
    PromptVariable,
)
from blogus.infrastructure.fs.walk import discovery_mode
from blogus.infrastructure.git.repo import GitRepo
from blogus.shared.exceptions import (
    AlreadyExists,
    BlogusError,
    InvalidInput,
    NotFound,
)

PRUF = "npx -y @agentskillspro/pruf"
DOCS = "https://blogus.agentskillspro.com/docs/"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
PROVIDER_KEYS = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "MISTRAL_API_KEY",
    "OPENROUTER_API_KEY",
)


def project(path: str | Path | None = None) -> Config:
    """The project a command acts on: --path exactly, else discovered from the cwd."""
    root, explicit = project_root(path)
    cfg = load_config(root)
    cfg.explicit = explicit
    return cfg


def _scan(cfg: Config, kinds: tuple[str, ...] | None = None) -> ScanResult:
    return scan(cfg.root, kinds or KINDS, cfg.exclude)


def _label(a: Artifact | lockfile.Change) -> str:
    if a.kind == "code":
        return a.id
    return f"{a.name} ({a.path})" if a.name and a.name not in a.path else a.path


# --------------------------------------------------------------------- status


def status(cfg: Config) -> Result:
    result = _scan(cfg)
    data: dict = {
        "root": str(cfg.root),
        "initialized": cfg.initialized,
        "discovery": discovery_mode(cfg.root),
        "artifacts": result.counts(),
        "lock": {"path": f"{BLOGUS_DIR}/{LOCK_FILE}", "exists": cfg.lock_path.is_file()},
        "problems": len(result.problems),
        "drift": None,
    }
    nxt: list[str] = []
    if cfg.lock_path.is_file():
        lock = lockfile.load(cfg.lock_path)
        changes = lockfile.compare(lock, result, cfg.kinds)
        data["lock"].update({"version": lock.version, "entries": len(lock.entries)})
        data["drift"] = {
            s: sum(1 for c in changes if c.status == s) for s in ("changed", "added", "removed")
        }
        if changes:
            nxt = [cfg.cmd("verify"), cfg.cmd("diff"), cfg.cmd("lock")]
        elif lock.is_legacy:
            nxt = [cfg.cmd("lock")]
        else:
            nxt = [cfg.cmd("verify")]
    else:
        nxt = (
            [cfg.cmd("scan"), cfg.cmd("lock")]
            if result.artifacts
            else [cfg.cmd("new") + " <name>", cfg.cmd("scan")]
        )
    return Result("status", data, [], nxt)


# ----------------------------------------------------------------------- scan


def scan_op(cfg: Config, kinds: tuple[str, ...] | None = None) -> Result:
    result = _scan(cfg, kinds)
    findings = [
        Finding(p.code, "warning", p.message, path=p.path, line=p.line, next=cfg.cmd("check"))
        for p in result.problems
    ]
    data = {
        "root": str(cfg.root),
        "discovery": discovery_mode(cfg.root),
        "counts": result.counts(),
        "artifacts": [a.to_dict() for a in result.artifacts],
        "markers": [
            {"path": m.path, "line": m.line, "name": m.name, "hash": m.hash} for m in result.markers
        ],
    }
    if result.code_files:
        data["coverage"] = {
            "code_files": result.code_files,
            # Files that import an LLM SDK but had no call blogus could find:
            # their prompts are not locked.
            "uncovered": [{"path": p, "sdk": sdk} for p, sdk in result.uncovered],
        }
    nxt = [cfg.cmd("lock")] if result.artifacts and not cfg.lock_path.is_file() else []
    return Result("scan", data, findings, nxt)


# ----------------------------------------------------------------------- list


def list_prompts(cfg: Config) -> Result:
    result = _scan(cfg, ("prompt-file",))
    prompts = []
    for a in result.artifacts:
        parsed = result.prompt_files.get(a.path)
        item = {"name": a.name, "path": a.path, "sha256": a.sha256}
        if parsed:
            item.update(
                {
                    "description": parsed.metadata.description,
                    "variables": PromptParser().extract_variables(parsed.content),
                    "model": parsed.metadata.model.id,
                }
            )
        prompts.append(item)
    nxt = [] if prompts else [cfg.cmd("new") + " <name>"]
    return Result("list", {"prompts": prompts}, [], nxt)


# ----------------------------------------------------------------------- refs


def resolve(result: ScanResult, ref: str) -> Artifact:
    """Find an artifact by id, name or path (a skill's directory works too)."""
    ref_norm = ref.strip().replace("\\", "/").removeprefix("./").rstrip("/")
    exact = [a for a in result.artifacts if a.id == ref_norm or a.path == ref_norm]
    if len(exact) == 1:
        return exact[0]
    candidates = [
        a
        for a in result.artifacts
        if a.name == ref_norm
        or (a.kind == "skill" and a.path.removesuffix("/SKILL.md") == ref_norm)
        or (a.kind == "prompt-file" and Path(a.path).stem == ref_norm)
    ]
    if not candidates:
        candidates = exact
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise NotFound(
            f"nothing named {ref!r}: use a prompt or skill name, a path, or an id from `blogus scan`",
            next=["blogus scan", "blogus list"],
        )
    raise InvalidInput(
        f"{ref!r} matches {len(candidates)} things: " + ", ".join(sorted(a.id for a in candidates)),
        next=[shlex.join(["blogus", "show", sorted(a.id for a in candidates)[0]])],
        code="ambiguous",
    )


def _lock_state(cfg: Config, a: Artifact) -> dict:
    if not cfg.lock_path.is_file():
        return {"locked": False, "matches": None}
    try:
        lock = lockfile.load(cfg.lock_path)
    except Exception:
        return {"locked": False, "matches": None}
    entry = lock.entries.get(a.id)
    if entry is None or lock.is_legacy:
        return {"locked": entry is not None, "matches": None}
    return {"locked": True, "matches": entry.get("sha256") == a.sha256}


def show(cfg: Config, ref: str) -> Result:
    result = _scan(cfg)
    a = resolve(result, ref)
    data = a.to_dict()
    data["lock"] = _lock_state(cfg, a)
    if a.kind == "code":
        data["content"] = a.text
    else:
        data["content"] = (cfg.root / a.path).read_text(encoding="utf-8", errors="replace")
    if a.kind == "prompt-file" and a.path in result.prompt_files:
        parsed = result.prompt_files[a.path]
        data["variables"] = PromptParser().extract_variables(parsed.content)
        data["model"] = parsed.metadata.model.id
    nxt = []
    if data["lock"]["matches"] is False:
        nxt = [cfg.cmd("diff", a.id), cfg.cmd("lock")]
    elif not data["lock"]["locked"]:
        nxt = [cfg.cmd("lock")]
    return Result("show", data, [], nxt)


# --------------------------------------------------------------------- render


def parse_vars(pairs: tuple[str, ...] | list[str]) -> dict[str, str]:
    values = {}
    for pair in pairs:
        if "=" not in pair:
            raise InvalidInput(
                f"--var expects NAME=VALUE, got {pair!r}",
                next=["blogus render <name> --var text=hello"],
            )
        key, _, value = pair.partition("=")
        values[key.strip()] = value
    return values


def prepare(cfg: Config, name: str, values: dict[str, str]):
    """Parse a prompt file and check its variables. Returns (artifact, parsed, messages)."""
    result = _scan(cfg, ("prompt-file",))
    a = resolve(result, name)
    parsed = result.prompt_files.get(a.path)
    if parsed is None:
        raise InvalidInput(
            f"{a.path} does not parse", next=[cfg.cmd("check")], code="prompt_invalid"
        )
    parser = PromptParser()
    defaults = {v.name: v.default for v in parsed.metadata.variables if v.default is not None}
    merged = {**defaults, **values}
    required = {v.name for v in parsed.metadata.variables if v.required and v.default is None}
    used = set(parser.extract_variables(parsed.content))
    missing = sorted((required | used) - set(merged))
    if missing:
        raise InvalidInput(
            f"{a.name} needs {', '.join(missing)}",
            next=[cfg.cmd("render", a.name, *[x for m in missing for x in ("--var", f"{m}=...")])],
            code="missing_variables",
        )
    messages = parser.to_messages(parsed.blocks, merged)
    return a, parsed, messages


def render(cfg: Config, name: str, values: dict[str, str]) -> Result:
    a, parsed, messages = prepare(cfg, name, values)
    text = "\n\n".join(
        m["content"] if len(messages) == 1 else f"[{m['role']}]\n{m['content']}" for m in messages
    )
    return Result(
        "render", {"name": a.name, "path": a.path, "messages": messages, "text": text}, [], []
    )


# ---------------------------------------------------------------------- check


def check(cfg: Config, strict: bool = False) -> Result:
    result = _scan(cfg)
    parser = PromptParser()
    findings: list[Finding] = []

    hints = {
        "prompt.parse": lambda p: f"fix the front matter in {p.path}",
        "scan.unsupported-name": lambda p: "rename the file",
        "marker.duplicate": lambda p: cfg.cmd("fix", "--dry-run"),
        "code.whole-file": lambda p: (
            "move the prompt into a .prompt file and load it with blogus.load_prompt"
        ),
    }
    for p in result.problems:
        findings.append(
            Finding(
                p.code,
                "warning" if p.code in ("marker.duplicate", "code.whole-file") else "error",
                p.message,
                path=p.path,
                line=p.line,
                kind="prompt-file" if p.code == "prompt.parse" else None,
                next=hints.get(p.code, lambda p: None)(p),
            )
        )
    for a in result.by_kind("prompt-file"):
        parsed = result.prompt_files.get(a.path)
        if not parsed:
            continue
        if not parsed.content.strip():
            findings.append(
                Finding(
                    "prompt.empty", "error", "the prompt has no content", path=a.path, kind=a.kind
                )
            )
        defined = {v.name for v in parsed.metadata.variables}
        used = parser.extract_variables(parsed.content)
        undefined = [v for v in used if v not in defined]
        if defined and undefined:
            findings.append(
                Finding(
                    "prompt.undefined-var",
                    "warning",
                    f"uses {', '.join(undefined)} but front matter `variables` doesn't list them",
                    path=a.path,
                    kind=a.kind,
                )
            )
    for a in result.by_kind("skill"):
        if a.meta.get("frontmatter") is False:
            findings.append(
                Finding(
                    "skill.no-frontmatter",
                    "error",
                    "SKILL.md has no YAML front matter, so agents can't discover the skill",
                    path=a.path,
                    kind=a.kind,
                    next=f"{PRUF} check {Path(a.path).parent.as_posix()}",
                )
            )
        elif not a.meta.get("description"):
            findings.append(
                Finding(
                    "skill.no-description",
                    "warning",
                    "SKILL.md front matter has no description; agents pick skills by description",
                    path=a.path,
                    kind=a.kind,
                    next=f"{PRUF} check {Path(a.path).parent.as_posix()}",
                )
            )
    for a in result.by_kind("code"):
        if a.meta.get("whole_file"):
            continue  # hashed as a whole file: marker hashes don't apply (code.whole-file says so)
        if a.marker and a.marker.hash and not hash_matches(a.marker.hash, a.sha256):
            findings.append(
                Finding(
                    "marker.outdated",
                    "warning",
                    f"@blogus:{a.marker.name} records sha256:{a.marker.hash[:12]} but the call's prompt "
                    f"is now sha256:{a.sha256[:12]}",
                    path=a.path,
                    line=a.marker.line,
                    kind=a.kind,
                    next=cfg.cmd("fix", "--yes"),
                )
            )
        elif not a.marker:
            findings.append(
                Finding(
                    "code.unmarked",
                    "info",
                    f"{a.api} call without a @blogus marker (it is still locked as {a.id})",
                    path=a.path,
                    line=a.line,
                    kind=a.kind,
                    next=cfg.cmd("fix"),
                )
            )
    for m in result.markers:
        findings.append(
            Finding(
                "marker.dangling",
                "warning",
                f"@blogus:{m.name} is not directly above an LLM call blogus recognises",
                path=m.path,
                line=m.line,
                kind="code",
            )
        )
    if strict:
        for f in findings:
            if f.severity == "warning":
                f.severity = "error"
    nxt = sorted({f.next for f in findings if f.next and f.severity != "info"})
    data = {"checked": result.counts(), "strict": strict}
    return Result("check", data, findings, nxt)


# ----------------------------------------------------------------------- lock


def ensure_initialized(cfg: Config) -> bool:
    """Create .blogus/ with a default config if it is missing. True if created."""
    if cfg.config_path.is_file():
        return False
    cfg.blogus_dir.mkdir(parents=True, exist_ok=True)
    cfg.config_path.write_text(CONFIG_TEMPLATE.format(model=DEFAULT_MODEL), encoding="utf-8")
    return True


def lock(cfg: Config, mode: str = "write") -> Result:
    """mode: write | dry-run | check (exit 1 if the lock would change)."""
    result = _scan(cfg, cfg.kinds)
    unsupported = [p.path for p in result.problems if p.code == "scan.unsupported-name"]
    if unsupported:  # locking now would approve a skill without some of its files
        raise BlogusError(
            f"can't lock {len(unsupported)} file(s) whose names have a newline, backslash or invalid "
            f"UTF-8: {', '.join(repr(u) for u in unsupported[:5])}; rename them first",
            next=[cfg.cmd("scan")],
            code="unsupported_names",
        )
    new = lockfile.build(result.artifacts)
    problem = lockfile.validate(new)
    if problem:  # never write a lock blogus itself would refuse to read
        raise BlogusError(
            f"cannot write a valid lock: {problem}", next=[cfg.cmd("check")], code="lock_unwritable"
        )
    old: dict = {}
    if cfg.lock_path.is_file():
        try:
            old = lockfile.load(cfg.lock_path).raw
        except Exception:
            old = {}
    changes = lockfile.diff_locks(old, new)
    upgraded = bool(old) and old.get("version") != lockfile.LOCK_VERSION
    up_to_date = cfg.lock_path.is_file() and cfg.lock_path.read_text(
        encoding="utf-8"
    ) == lockfile.render(new)
    data = {
        "path": f"{BLOGUS_DIR}/{LOCK_FILE}",
        "entries": len(new["entries"]),
        "counts": result.counts(),
        "changes": [c.to_dict() for c in changes],
        "upgraded_from_v1": upgraded,
        "written": False,
        "up_to_date": up_to_date,
    }
    findings: list[Finding] = []
    nxt: list[str] = []
    if mode == "write":
        created = ensure_initialized(cfg)
        data["initialized"] = created
        data["written"] = lockfile.write(cfg.lock_path, new)
        nxt = [f"git add {BLOGUS_DIR}/{LOCK_FILE}"] if data["written"] else []
    elif mode == "check" and not up_to_date:
        findings.append(
            Finding(
                "lock.stale",
                "error",
                f"{BLOGUS_DIR}/{LOCK_FILE} is out of date ({len(changes)} change(s))",
                path=f"{BLOGUS_DIR}/{LOCK_FILE}",
                next=cfg.cmd("lock"),
            )
        )
        nxt = [cfg.cmd("diff"), cfg.cmd("lock")]
    elif mode == "dry-run" and not up_to_date:
        nxt = [cfg.cmd("lock")]
    return Result("lock", data, findings, nxt)


# --------------------------------------------------------------------- verify


def _load_lock(cfg: Config):
    """Load the lock; errors point at commands for this project (--path kept)."""
    try:
        return lockfile.load(cfg.lock_path)
    except BlogusError as e:
        e.next = [
            cfg.cmd(*step.split()[1:]) if step.startswith("blogus ") else step for step in e.next
        ]
        raise


def verify(cfg: Config) -> Result:
    lk = _load_lock(cfg)
    result = _scan(cfg)
    changes = lockfile.compare(lk, result, cfg.kinds)
    # A file blogus can't represent would silently fall out of the lock.
    findings: list[Finding] = [
        Finding(p.code, "error", p.message, path=p.path, next="rename the file")
        for p in result.problems
        if p.code == "scan.unsupported-name"
    ]
    for c in changes:
        if c.status == "changed":
            detail = ""
            if c.files:
                parts = [f"{k}: {', '.join(v)}" for k, v in c.files.items() if v]
                detail = f" ({'; '.join(parts)})" if parts else ""
            findings.append(
                Finding(
                    "lock.changed",
                    "error",
                    f"{_label(c)} changed since it was locked{detail}",
                    path=c.path,
                    kind=c.kind,
                    next=cfg.cmd("diff", c.id),
                )
            )
        elif c.status == "removed":
            findings.append(
                Finding(
                    "lock.removed",
                    "error",
                    f"{_label(c)} is in the lock but no longer exists",
                    path=c.path,
                    kind=c.kind,
                    next=cfg.cmd("lock"),
                )
            )
        else:
            findings.append(
                Finding(
                    "lock.unlocked",
                    "error",
                    f"{_label(c)} is new and not in the lock",
                    path=c.path,
                    kind=c.kind,
                    next=cfg.cmd("show", c.id),
                )
            )
    if lk.is_legacy:
        findings.append(
            Finding(
                "lock.v1",
                "warning",
                "prompts.lock is version 1 (blogus 0.3): only .prompt files are covered. "
                "`blogus lock` upgrades it to cover skills, agent instructions and code",
                path=f"{BLOGUS_DIR}/{LOCK_FILE}",
                next=cfg.cmd("lock"),
            )
        )
    data = {
        "lock_version": lk.version,
        "checked": len(lk.entries),
        "kinds": list(cfg.kinds),
        "changes": [c.to_dict() for c in changes],
    }
    nxt = [cfg.cmd("diff"), cfg.cmd("lock")] if changes else []
    return Result("verify", data, findings, nxt)


# ----------------------------------------------------------------- diff, log


def _git_paths(a: Artifact | lockfile.Change) -> list[str]:
    if a.kind == "skill":
        parent = Path(a.path).parent.as_posix()
        return [parent if parent != "." else "."]
    return [a.path]


def lock_commit(cfg: Config) -> str | None:
    """The commit that last changed prompts.lock: the reviewed state."""
    commits = GitRepo(cfg.root).history([f"{BLOGUS_DIR}/{LOCK_FILE}"], limit=1)
    return commits[0].sha if commits else None


def diff(cfg: Config, ref: str | None = None) -> Result:
    """What changed in locked prompts since the lock was last committed."""
    repo = GitRepo(cfg.root)
    if not repo.is_git_repo:
        raise InvalidInput(
            "diff needs a git repository to know what the locked versions looked like",
            next=[cfg.cmd("verify")],
            code="not_a_git_repo",
        )
    _load_lock(cfg)  # a missing or broken lock is the first thing to fix
    base = lock_commit(cfg)
    base_note = None
    if base is None:
        lk = lockfile.load(cfg.lock_path)
        base = "HEAD" if repo.head() else None
        base_note = "prompts.lock is not committed yet: showing changes against it and HEAD"
    else:
        # The reviewed state is the lock as committed, not the working copy.
        text = repo.file_at(base, f"{BLOGUS_DIR}/{LOCK_FILE}")
        lk = lockfile.parse(text or "", LOCK_FILE)
        if repo.is_dirty([f"{BLOGUS_DIR}/{LOCK_FILE}"]):
            base_note = "prompts.lock has uncommitted edits: comparing with its last commit"
    result = _scan(cfg)
    changes = lockfile.compare(lk, result, cfg.kinds)
    if ref:
        wanted = ref.strip().removeprefix("./").rstrip("/")
        try:
            target = resolve(result, ref)
        except NotFound:
            target = None
        matched = [
            c for c in changes if (target and c.id == target.id) or wanted in (c.id, c.path, c.name)
        ]
        if not matched and target is None:
            raise NotFound(
                f"nothing named {ref!r} in the project or the lock", next=[cfg.cmd("verify")]
            )
        changes = matched or [
            lockfile.Change(target.id, "unchanged", target.kind, target.path, target.name)
        ]
    items = []
    for c in changes:
        paths = _git_paths(c)
        patch, untracked = "", ""
        try:
            if base:
                patch = repo._run(
                    ["diff", "--no-color", "--no-ext-diff", base, "--", *paths], check=False
                )
            untracked = repo._run(
                ["ls-files", "-z", "--others", "--exclude-standard", "--", *paths], check=False
            )
            for new_file in [p for p in untracked.split("\0") if p]:
                # New files have no history: show their whole content as added.
                patch += repo._run(
                    [
                        "diff",
                        "--no-color",
                        "--no-ext-diff",
                        "--no-index",
                        "--",
                        "/dev/null",
                        new_file,
                    ],
                    check=False,
                )
        except Exception:
            pass
        item = c.to_dict()
        item["patch"] = patch
        new_files = [p for p in untracked.split("\0") if p]
        if new_files:
            item["untracked_files"] = new_files
        items.append(item)
    data = {"base": base, "note": base_note, "changes": items}
    nxt = [cfg.cmd("lock")] if any(c.status != "unchanged" for c in changes) else []
    return Result("diff", data, [], nxt)


def history(cfg: Config, ref: str, limit: int = 20, patch: bool = False) -> Result:
    result = _scan(cfg)
    a = resolve(result, ref)
    repo = GitRepo(cfg.root)
    commits = repo.history(_git_paths(a), limit=limit, patch=patch)
    data = {"id": a.id, "kind": a.kind, "path": a.path, "commits": [c.to_dict() for c in commits]}
    nxt = [] if repo.is_git_repo else ["git init"]
    return Result("history", data, [], nxt)


# ------------------------------------------------------------------------ fix


def _marker_name(a: Artifact, taken: set[str]) -> str:
    base = re.sub(r"[^\w.-]+", "-", a.symbol or a.api or "prompt").strip("-").lower() or "prompt"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}-{n}", n + 1
    taken.add(name)
    return name


MARKER_RE = re.compile(r"@blogus:[\w.-]+(?:@v\d+)?(?:\s+sha256:[a-fA-F0-9]+)?")


def fix(cfg: Config, apply: bool) -> Result:
    result = _scan(cfg, ("code",))
    taken = {a.marker.name for a in result.artifacts if a.marker and a.marker.name}
    plan = []
    for a in result.artifacts:
        if a.meta.get("whole_file"):
            continue  # a marker can't hold the hash of the file it is written into
        if a.marker:
            if a.marker.hash and not hash_matches(a.marker.hash, a.sha256):
                plan.append(
                    {
                        "action": "update",
                        "id": a.id,
                        "path": a.path,
                        "line": a.marker.line,
                        "marker": f"@blogus:{a.marker.name} sha256:{a.sha256[:16]}",
                    }
                )
            continue
        if not a.meta.get("markable", True):
            continue  # call-like text in a string or regex: a comment there would change it
        name = _marker_name(a, taken)
        plan.append(
            {
                "action": "add",
                "id": a.id,
                "path": a.path,
                "line": int(a.meta.get("stmt_line") or a.line),
                "marker": f"@blogus:{name} sha256:{a.sha256[:16]}",
                "_artifact": a,
                "_name": name,
            }
        )
    applied = 0
    findings: list[Finding] = []
    if apply:
        # Bottom-up per file so earlier insertions don't shift later lines.
        for item in sorted(plan, key=lambda p: (p["path"], -p["line"])):
            path = cfg.root / item["path"]
            if item["action"] == "add":
                try:
                    insert_marker(cfg.root, item["_artifact"], item["_name"])
                except MarkerInsertError as e:
                    item["skipped"] = str(e)
                    findings.append(
                        Finding(
                            "fix.skipped",
                            "warning",
                            f"no marker added: {e}",
                            path=item["path"],
                            line=item["line"],
                            kind="code",
                        )
                    )
                    continue
            else:
                # Bytes in, bytes out: keep the file's line endings exactly.
                lines = path.read_bytes().decode("utf-8").splitlines(keepends=True)
                i = item["line"] - 1
                lines[i] = MARKER_RE.sub(item["marker"], lines[i], count=1)
                path.write_bytes("".join(lines).encode("utf-8"))
            applied += 1
    for item in plan:
        item.pop("_artifact", None)
        item.pop("_name", None)
    data = {"planned": plan, "applied": applied}
    if not plan:
        nxt = []
    elif apply:
        nxt = [cfg.cmd("lock")]
    else:
        nxt = [cfg.cmd("fix", "--yes")]
    return Result("fix", data, findings, nxt)


# ----------------------------------------------------------------------- init


EXAMPLE_PROMPT = """---
name: summarize
description: Summarize text for a busy reader
variables:
  - name: text
    description: The text to summarize
---

<system>
You write short, accurate summaries. Keep names, numbers and decisions.
</system>

<user>
Summarize in three bullet points:

{{text}}
</user>
"""


def init(path: Path | None, force: bool = False, examples: bool = False) -> Result:
    root = Path(path or Path.cwd()).resolve()
    if path is not None and not root.is_dir():
        raise InvalidInput(
            f"--path {path} is not a directory", next=["blogus init"], code="bad_path"
        )
    # Paths only: the existing config may be the broken thing --force replaces.
    cfg = Config(
        root=root,
        initialized=(root / BLOGUS_DIR).is_dir(),
        model=None,
        judge=None,
        explicit=path is not None,
    )
    existed = cfg.config_path.is_file()
    created: list[str] = []
    if existed and not force:
        data = {"root": str(root), "already_initialized": True, "created": []}
        return Result(
            "init",
            data,
            [],
            [cfg.cmd("lock")] if not cfg.lock_path.is_file() else [cfg.cmd("status")],
        )
    cfg.blogus_dir.mkdir(parents=True, exist_ok=True)
    cfg.config_path.write_text(CONFIG_TEMPLATE.format(model=DEFAULT_MODEL), encoding="utf-8")
    created.append(f"{BLOGUS_DIR}/{CONFIG_FILE}")
    if examples:
        example = root / "prompts" / "summarize.prompt"
        if not example.exists():
            example.parent.mkdir(parents=True, exist_ok=True)
            example.write_text(EXAMPLE_PROMPT, encoding="utf-8")
            created.append("prompts/summarize.prompt")
    data = {"root": str(root), "already_initialized": existed, "created": created}
    return Result("init", data, [], [cfg.cmd("lock"), f"add `blogus verify` to CI: {DOCS}ci/"])


# ------------------------------------------------------------------------ new


def new_prompt(
    cfg: Config,
    name: str,
    content: str | None = None,
    description: str = "",
    model: str | None = None,
    directory: str = "prompts",
    force: bool = False,
) -> Result:
    if not NAME_RE.match(name):
        raise InvalidInput(
            f"{name!r} is not a valid prompt name: use lowercase letters, digits, '-', '_' or '.'",
            next=[
                cfg.cmd(
                    "new", re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip("-") or "my-prompt"
                )
            ],
        )
    path = cfg.root / directory / f"{name}.prompt"
    rel = path.relative_to(cfg.root).as_posix()
    if path.exists() and not force:
        raise AlreadyExists(
            f"{rel} already exists", next=[cfg.cmd("show", name), cfg.cmd("new", name, "--force")]
        )
    body = (
        content
        if content is not None
        else "<system>\nYou are a helpful assistant.\n</system>\n\n<user>\n{{input}}\n</user>\n"
    )
    parser = PromptParser()
    variables = [PromptVariable(name=v) for v in parser.extract_variables(body)]
    meta = PromptMetadata(
        name=name,
        description=description,
        author=os.environ.get("USER", "unknown"),
        model=ModelConfig(id=model),
        variables=variables,
    )
    parser.write_file(path, meta, body)
    data = {"name": name, "path": rel, "variables": [v.name for v in variables]}
    return Result(
        "new",
        data,
        [],
        [
            cfg.cmd("render", name, *[x for v in variables for x in ("--var", f"{v.name}=...")]),
            cfg.cmd("lock"),
        ],
    )


# --------------------------------------------------------------------- config


def config_op(cfg: Config) -> Result:
    from blogus.infrastructure.asp import config as asp_config

    token_source = asp_config.token_source()
    data = {
        "root": str(cfg.root),
        "initialized": cfg.initialized,
        "config_file": f"{BLOGUS_DIR}/{CONFIG_FILE}" if cfg.config_path.is_file() else None,
        "model": {"value": cfg.model.value, "source": cfg.model.source},
        "judge": {"value": cfg.judge.value, "source": cfg.judge.source},
        "scan_exclude": cfg.exclude,
        "lock_kinds": list(cfg.kinds),
        "llm_extra_installed": importlib.util.find_spec("litellm") is not None,
        "provider_keys": {k: bool(os.environ.get(k)) for k in PROVIDER_KEYS},
        "agentskillspro": {
            "api_url": asp_config.api_url(),
            "config_file": str(asp_config.config_path()),
            "token": token_source,
        },
    }
    nxt = []
    if not data["llm_extra_installed"]:
        nxt.append("uv tool install 'blogus[llm]'  # only needed for exec, compare, analyze, test")
    return Result("config", data, [], nxt)
