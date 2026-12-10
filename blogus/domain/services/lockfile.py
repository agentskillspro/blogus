"""prompts.lock: what every prompt looked like when it was last reviewed.

Version 2 (written by blogus 0.4+):

    {
      "entries": {
        "<id>": {"kind": "...", "path": "...", "sha256": "...", ...}
      },
      "generator": "blogus/0.4.0 code/1",
      "hash": "sha256",
      "version": 2
    }

It holds hashes and locations only, never prompt text, and nothing from git,
so locking twice gives the same file. The file is canonical JSON (sorted keys,
two-space indent, trailing newline); see hashing.canonical_json.

Version 1 files (blogus 0.3) are read so `verify` keeps working until the
next `blogus lock`, which always writes version 2.
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from blogus import __version__
from blogus.domain.services import hashing
from blogus.domain.services.detection_engine import CODE_EXTRACTION, Artifact, ScanResult
from blogus.shared.exceptions import LockInvalid, LockMissing

LOCK_VERSION = 2
ENTRY_KEYS = {"kind", "path", "sha256", "name", "tool", "files", "api", "symbol", "span"}


@dataclass
class Lock:
    version: int
    entries: dict[str, dict]
    path: Path | None = None
    raw: dict = field(default_factory=dict)

    @property
    def is_legacy(self) -> bool:
        return self.version == 1


def build(artifacts: list[Artifact]) -> dict:
    return {
        "entries": {a.id: a.lock_entry() for a in sorted(artifacts, key=lambda a: a.id)},
        "generator": f"blogus/{__version__} code/{CODE_EXTRACTION}",
        "hash": "sha256",
        "version": LOCK_VERSION,
    }


def render(lock: dict) -> str:
    return hashing.canonical_json(lock)


HEX64 = re.compile(r"^[0-9a-f]{64}$")
TOP_KEYS = {"entries", "generator", "hash", "version"}
KINDS = ("prompt-file", "skill", "agent-instructions", "code")
MAX_LABEL = 200
MAX_PATH = 1024


def _label(value, max_len: int) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= max_len
        and "\n" not in value
        and "\r" not in value
    )


def validate(data: dict) -> str | None:
    """Why `data` is not a valid v2 lock, or None. The same allow-list as the API."""
    unknown = set(data) - TOP_KEYS
    if unknown:
        return f"unknown key {sorted(unknown)[0]!r}"
    if data.get("hash") != "sha256":
        return 'hash must be "sha256"'
    if not _label(data.get("generator"), MAX_LABEL):
        return "generator must be a short string"
    entries = data.get("entries")
    if not isinstance(entries, dict):
        return "entries must be an object"
    for entry_id, e in entries.items():
        where = f"entries[{entry_id!r}]"
        if not _label(entry_id, MAX_PATH):
            return f"{where}: invalid id"
        if not isinstance(e, dict):
            return f"{where} must be an object"
        extra = set(e) - ENTRY_KEYS
        if extra:
            return f"{where}: unknown key {sorted(extra)[0]!r}"
        if e.get("kind") not in KINDS:
            return f"{where}.kind must be one of {', '.join(KINDS)}"
        if not _label(e.get("path"), MAX_PATH):
            return f"{where}.path must be a path"
        if not isinstance(e.get("sha256"), str) or not HEX64.match(e["sha256"]):
            return f"{where}.sha256 must be 64 lowercase hex characters"
        for key in ("name", "tool", "api", "symbol"):
            if key in e and not _label(e[key], MAX_LABEL):
                return f"{where}.{key} must be a short single-line string"
        if "files" in e:
            files = e["files"]
            if e["kind"] != "skill" or not isinstance(files, dict):
                return f"{where}.files is only allowed on skills, as an object"
            for name, sha in files.items():
                if (
                    not hashing.valid_member_path(name)
                    or not isinstance(sha, str)
                    or not HEX64.match(sha)
                ):
                    return f"{where}.files[{name!r}] is invalid"
        if "span" in e:
            span = e["span"]
            ok = (
                isinstance(span, dict)
                and set(span) == {"start_line", "end_line"}
                and all(type(span[k]) is int and span[k] >= 0 for k in span)
            )
            if not ok:
                return f"{where}.span must be {{start_line, end_line}}"
    return None


def load(path: Path) -> Lock:
    if not path.is_file():
        raise LockMissing(
            f"no lock file at {path.parent.name}/{path.name}",
            next=["blogus lock"],
        )
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise LockInvalid(f"{path.name} is not UTF-8", next=["blogus lock"]) from e
    lock = parse(text, path.name)
    lock.path = path
    return lock


def parse(text: str, name: str = "prompts.lock") -> Lock:
    """A lock from its JSON text (also used for the version in a past commit)."""
    path = Path(name)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise LockInvalid(
            f"{path.name} is not valid JSON ({e}); if it has merge conflict markers, "
            "resolve them or regenerate it",
            next=["blogus lock"],
        ) from e
    if not isinstance(data, dict):
        raise LockInvalid(f"{path.name} must be a JSON object", next=["blogus lock"])

    version = data.get("version", 1 if "prompts" in data or not data else None)
    if version == 1:
        entries = {}
        for name, info in (data.get("prompts") or {}).items():
            if not isinstance(info, dict) or not isinstance(info.get("file"), str):
                raise LockInvalid(
                    f"{path.name} (version 1) has a malformed entry {name!r}", next=["blogus lock"]
                )
            # 0.3 wrote str(Path), so locks made on Windows use backslashes.
            rel = info["file"].replace("\\", "/")
            entries[rel] = {
                "kind": "prompt-file",
                "path": rel,
                "name": name,
                "legacy_hash": str(info.get("content_hash", "")),
            }
        return Lock(version=1, entries=entries, path=None, raw=data)
    if version != LOCK_VERSION or type(version) is not int:
        raise LockInvalid(
            f"{path.name} has version {version!r}; this blogus ({__version__}) reads versions 1 and 2",
            next=["uv tool upgrade blogus", "blogus lock"],
        )
    problem = validate(data)
    if problem:
        raise LockInvalid(f"{path.name} is not a valid lock: {problem}", next=["blogus lock"])
    return Lock(version=2, entries=data["entries"], path=None, raw=data)


def write(path: Path, lock: dict) -> bool:
    """Write the lock file. Returns False when it was already identical."""
    text = render(lock)
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".lock.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)
    return True


@dataclass
class Change:
    id: str
    status: str  # changed | removed | added
    kind: str
    path: str
    name: str | None = None
    locked: str | None = None
    current: str | None = None
    files: dict[str, list[str]] | None = (
        None  # skills: {"changed": [...], "added": [...], "removed": [...]}
    )

    def to_dict(self) -> dict:
        d = {"id": self.id, "status": self.status, "kind": self.kind, "path": self.path}
        for key in ("name", "locked", "current", "files"):
            if getattr(self, key) is not None:
                d[key] = getattr(self, key)
        return d


LEGACY_FRONTMATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def legacy_v1_body(text: str) -> str:
    """The prompt body exactly as blogus 0.3 hashed it for v1 locks."""
    m = LEGACY_FRONTMATTER.match(text)
    return text[m.end() :].strip() if m else text.strip()


def _file_changes(locked: dict, current: dict) -> dict[str, list[str]]:
    return {
        "changed": sorted(f for f in locked.keys() & current.keys() if locked[f] != current[f]),
        "added": sorted(current.keys() - locked.keys()),
        "removed": sorted(locked.keys() - current.keys()),
    }


def compare(lock: Lock, scan: ScanResult, kinds: tuple[str, ...]) -> list[Change]:
    """Differences between the lock and what is on disk now, sorted by id."""
    current = {a.id: a for a in scan.artifacts}
    changes: list[Change] = []

    if lock.is_legacy:
        for entry_id, entry in lock.entries.items():
            path = scan.root / entry["path"]
            if not path.is_file():
                changes.append(
                    Change(entry_id, "removed", "prompt-file", entry["path"], entry.get("name"))
                )
                continue
            try:
                body = legacy_v1_body(path.read_text(encoding="utf-8"))
            except UnicodeDecodeError:
                body = None
            now = hashing.legacy_v1_hash(body) if body is not None else ""
            if now != entry.get("legacy_hash"):
                changes.append(
                    Change(
                        entry_id,
                        "changed",
                        "prompt-file",
                        entry["path"],
                        entry.get("name"),
                        locked=entry.get("legacy_hash"),
                        current=now or None,
                    )
                )
        locked_paths = {e["path"] for e in lock.entries.values()}
        for a in scan.by_kind("prompt-file"):
            if a.path not in locked_paths:
                changes.append(Change(a.id, "added", a.kind, a.path, a.name, current=a.sha256))
        return sorted(changes, key=lambda c: c.id)

    for entry_id, entry in lock.entries.items():
        artifact = current.get(entry_id)
        # What is on disk decides the kind: a lock entry can't opt out of a
        # check by claiming another kind.
        if entry.get("kind") not in kinds and (artifact is None or artifact.kind not in kinds):
            continue
        if artifact is None:
            changes.append(
                Change(
                    entry_id,
                    "removed",
                    entry["kind"],
                    entry.get("path", entry_id),
                    entry.get("name"),
                    locked=entry["sha256"],
                )
            )
        elif (
            artifact.sha256 != entry["sha256"]
            or artifact.kind != entry.get("kind")
            or (
                artifact.files is not None
                and isinstance(entry.get("files"), dict)
                and artifact.files != entry["files"]
            )
        ):
            files = None
            if artifact.files is not None and isinstance(entry.get("files"), dict):
                files = _file_changes(entry["files"], artifact.files)
            changes.append(
                Change(
                    entry_id,
                    "changed",
                    artifact.kind,
                    artifact.path,
                    artifact.name,
                    locked=entry["sha256"],
                    current=artifact.sha256,
                    files=files,
                )
            )
    for artifact_id, artifact in current.items():
        if artifact.kind in kinds and artifact_id not in lock.entries:
            changes.append(
                Change(
                    artifact_id,
                    "added",
                    artifact.kind,
                    artifact.path,
                    artifact.name,
                    current=artifact.sha256,
                )
            )
    return sorted(changes, key=lambda c: c.id)


def diff_locks(old: dict, new: dict) -> list[Change]:
    """What `blogus lock` is about to change in the lock file."""
    old_entries = old.get("entries", {}) if old.get("version") == LOCK_VERSION else {}
    new_entries = new["entries"]
    changes = []
    for key in sorted(old_entries.keys() | new_entries.keys()):
        before, after = old_entries.get(key), new_entries.get(key)
        if before is None:
            changes.append(
                Change(
                    key,
                    "added",
                    after["kind"],
                    after["path"],
                    after.get("name"),
                    current=after["sha256"],
                )
            )
        elif after is None:
            changes.append(
                Change(
                    key,
                    "removed",
                    before["kind"],
                    before.get("path", key),
                    before.get("name"),
                    locked=before["sha256"],
                )
            )
        elif before.get("sha256") != after["sha256"]:
            changes.append(
                Change(
                    key,
                    "changed",
                    after["kind"],
                    after["path"],
                    after.get("name"),
                    locked=before.get("sha256"),
                    current=after["sha256"],
                )
            )
    return changes
