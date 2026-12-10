"""prompts.lock: what every prompt looked like when it was last reviewed.

Version 2 (written by blogus 0.4+):

    {
      "entries": {
        "<id>": {"kind": "...", "path": "...", "sha256": "...", ...}
      },
      "generator": "blogus/0.4.0",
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
from dataclasses import dataclass, field
from pathlib import Path

from blogus import __version__
from blogus.domain.services import hashing
from blogus.domain.services.detection_engine import Artifact, ScanResult
from blogus.domain.services.prompt_parser import PromptParseError, PromptParser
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
        "generator": f"blogus/{__version__}",
        "hash": "sha256",
        "version": LOCK_VERSION,
    }


def render(lock: dict) -> str:
    return hashing.canonical_json(lock)


def load(path: Path) -> Lock:
    if not path.is_file():
        raise LockMissing(
            f"no lock file at {path.parent.name}/{path.name}",
            next=["blogus lock"],
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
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
            if not isinstance(info, dict) or "file" not in info:
                continue
            entries[info["file"]] = {
                "kind": "prompt-file",
                "path": info["file"],
                "name": name,
                "legacy_hash": info.get("content_hash", ""),
            }
        return Lock(version=1, entries=entries, path=path, raw=data)
    if version != LOCK_VERSION:
        raise LockInvalid(
            f"{path.name} has version {version!r}; this blogus ({__version__}) reads versions 1 and 2",
            next=["uv tool upgrade blogus", "blogus lock"],
        )
    entries = data.get("entries")
    if not isinstance(entries, dict) or not all(
        isinstance(e, dict) and isinstance(e.get("sha256"), str) and isinstance(e.get("kind"), str)
        for e in entries.values()
    ):
        raise LockInvalid(f"{path.name} has malformed entries", next=["blogus lock"])
    return Lock(version=2, entries=entries, path=path, raw=data)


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
        parser = PromptParser()
        for entry_id, entry in lock.entries.items():
            path = scan.root / entry["path"]
            if not path.is_file():
                changes.append(
                    Change(entry_id, "removed", "prompt-file", entry["path"], entry.get("name"))
                )
                continue
            try:
                body = parser.parse_string(path.read_text(encoding="utf-8")).content
            except (PromptParseError, UnicodeDecodeError):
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
        if entry.get("kind") not in kinds:
            continue
        artifact = current.get(entry_id)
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
        elif artifact.sha256 != entry["sha256"]:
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
