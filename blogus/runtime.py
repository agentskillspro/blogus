"""Load .prompt files from application code.

    from blogus import load_prompt

    messages = load_prompt("summarize", text=article)
    client.messages.create(model=..., system=messages[0]["content"], messages=messages[1:])

With verify=True the file must match .blogus/prompts.lock, so a deploy never
runs a prompt nobody locked.
"""

from pathlib import Path

from blogus.config import BLOGUS_DIR, LOCK_FILE, find_root
from blogus.domain.services import hashing, lockfile
from blogus.domain.services.prompt_parser import PromptParser
from blogus.shared.exceptions import InvalidInput, NotFound


class PromptChanged(InvalidInput):
    code = "prompt_changed"


def _find(root: Path, name: str) -> Path:
    direct = root / "prompts" / f"{name}.prompt"
    if direct.is_file():
        return direct
    parser = PromptParser()
    for path in sorted(root.rglob("*.prompt")):
        if any(part in {"node_modules", ".venv", "venv", ".git"} for part in path.parts):
            continue
        if path.stem == name:
            return path
        try:
            if parser.parse_file(path).metadata.name == name:
                return path
        except Exception:
            continue
    raise NotFound(f"no prompt named {name!r} under {root}", next=["blogus list"])


def load_prompt(
    name: str, *, root: str | Path | None = None, verify: bool = False, **variables
) -> list[dict]:
    """The prompt's messages ([{"role", "content"}]) with {{variables}} filled in."""
    base = find_root(Path(root) if root else None)
    path = _find(base, name)
    data = path.read_bytes()
    if verify:
        lock = lockfile.load(base / BLOGUS_DIR / LOCK_FILE)
        rel = path.relative_to(base).as_posix()
        entry = lock.entries.get(rel)
        if entry is None or lock.is_legacy or entry.get("sha256") != hashing.hash_bytes(data):
            raise PromptChanged(
                f"{rel} does not match {BLOGUS_DIR}/{LOCK_FILE}", next=["blogus verify"]
            )
    parser = PromptParser()
    parsed = parser.parse_string(data.decode("utf-8"))
    missing = [v for v in parser.extract_variables(parsed.content) if v not in variables]
    defaults = {v.name: v.default for v in parsed.metadata.variables if v.default is not None}
    missing = [v for v in missing if v not in defaults]
    if missing:
        raise InvalidInput(
            f"{name} needs {', '.join(missing)}",
            next=[f"load_prompt({name!r}, " + ", ".join(f"{m}=..." for m in missing) + ")"],
            code="missing_variables",
        )
    return parser.to_messages(
        parsed.blocks, {**defaults, **{k: str(v) for k, v in variables.items()}}
    )
