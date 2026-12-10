"""Content hashes for the lock file.

The rules are small on purpose so other implementations (the AgentSkillsPro
API reimplements them in Rust) produce identical hashes. They are pinned by
tests/vectors/lock_hash.json.

Text canonicalization. Bytes that decode as UTF-8 and contain no NUL are text:
  1. drop one leading UTF-8 BOM,
  2. turn CRLF and lone CR into LF,
  3. drop trailing LFs, then add exactly one LF (empty stays empty).
Anything else is hashed as raw bytes. No Unicode normalization.

A file's hash is the lowercase hex SHA-256 of its canonical bytes.

A directory (a skill) hashes to the SHA-256 of the UTF-8 bytes of one line
per file, `"<file sha256>  <relative path>\\n"`, sorted by path (UTF-8 byte
order). Paths are relative, use "/" and contain no CR, LF, empty, "." or ".."
segments; files whose names break these rules are never part of a skill (blogus
reports them), so the line encoding is unambiguous. Paths are written as is:
this is not `sha256sum`'s escaped output format.

Skill membership (which files a skill's tree hash covers): every file blogus
lists under the directory holding SKILL.md, at any depth, nested skills
included. In a git work tree that is `git ls-files --cached --others
--exclude-standard`; elsewhere a directory walk. Never included: anything under
.git, node_modules, .venv, venv, __pycache__, .tox, .nox, .mypy_cache,
.ruff_cache, .pytest_cache, site-packages, dist, build, .next, coverage or
.blogus; .DS_Store, Thumbs.db and *.pyc files; paths matched by scan.exclude.
Symbolic links are read as the file they point to. A member whose path breaks
the rules above makes `lock` refuse and `verify` fail.

Lock JSON is serialized with sorted keys, two-space indent, "," between items
and ": " after keys (no trailing spaces), non-ASCII as UTF-8 (control
characters as \\uXXXX, lowercase hex), and a trailing newline. Locks hold only
strings, integers and objects (no floats, booleans or null).
"""

import hashlib
import json
from typing import Any

UTF8_BOM = b"\xef\xbb\xbf"


def is_text(data: bytes) -> bool:
    if b"\0" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def canonical(data: bytes) -> bytes:
    if not is_text(data):
        return data
    if data.startswith(UTF8_BOM):
        data = data[len(UTF8_BOM) :]
    data = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    data = data.rstrip(b"\n")
    return data + b"\n" if data else b""


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hash_bytes(data: bytes) -> str:
    """Hash of file content after canonicalization."""
    return sha256_hex(canonical(data))


def hash_text(text: str) -> str:
    return hash_bytes(text.encode("utf-8"))


def valid_member_path(path: str) -> bool:
    """Whether a relative path may be part of a skill tree hash."""
    if not path or path.startswith("/") or "\r" in path or "\n" in path or "\\" in path:
        return False
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:  # undecodable file name (surrogate escapes)
        return False
    return all(part not in ("", ".", "..") for part in path.split("/"))


def tree_hash(files: dict[str, str]) -> str:
    """Hash of a directory from {relative posix path: file sha256}."""
    bad = [p for p in files if not valid_member_path(p)]
    if bad:
        raise ValueError(f"paths not allowed in a tree hash: {bad!r}")
    lines = "".join(f"{files[path]}  {path}\n" for path in sorted(files))
    return sha256_hex(lines.encode("utf-8"))


def canonical_json(obj: Any) -> str:
    """The exact text blogus writes for JSON it hashes (and for prompts.lock)."""
    return json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def json_sha256(obj: Any) -> str:
    return sha256_hex(canonical_json(obj).encode("utf-8"))


def legacy_v1_hash(prompt_body: str) -> str:
    """The 16-hex hash blogus 0.3 stored in v1 lock files and markers."""
    return hashlib.sha256(prompt_body.encode("utf-8")).hexdigest()[:16]


def hash_matches(prefix: str, full: str, minimum: int = 12) -> bool:
    """Whether a (possibly shortened) hash in a marker refers to `full`."""
    prefix = prefix.lower()
    return len(prefix) >= minimum and full.startswith(prefix)
