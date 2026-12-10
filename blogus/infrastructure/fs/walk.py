"""List the files in a project, the same way every time.

Inside a git work tree this asks git (`git ls-files -co --exclude-standard`),
so .gitignore is respected and untracked-but-not-ignored files are included.
Outside git it walks the directory tree, pruning dependency and build folders.
Either way the result is sorted POSIX paths relative to the root.
"""

import fnmatch
import os
import subprocess
from pathlib import Path

from blogus.domain.services.hashing import valid_member_path

# Never part of a project's prompts, even when committed.
PRUNE_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".tox",
        ".nox",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        "site-packages",
        "dist",
        "build",
        ".next",
        "coverage",
    }
)


def _excluded(rel: str, patterns: list[str]) -> bool:
    for pat in patterns:
        pat = pat.strip()
        if not pat:
            continue
        if pat.endswith("/"):
            if rel.startswith(pat) or ("/" + pat) in ("/" + rel):
                return True
        elif fnmatch.fnmatch(rel, pat) or rel.startswith(pat.rstrip("/") + "/"):
            return True
    return False


def _git_files(root: Path) -> list[str] | None:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-co", "--exclude-standard", "-z"],
            cwd=root,
            capture_output=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    return [p for p in out.stdout.decode("utf-8", "surrogateescape").split("\0") if p]


def _walk_files(root: Path) -> list[str]:
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in PRUNE_DIRS]
        rel_dir = os.path.relpath(dirpath, root)
        for name in filenames:
            rel = name if rel_dir == "." else f"{rel_dir}/{name}"
            files.append(rel.replace(os.sep, "/"))
    return files


def discovery_mode(root: Path) -> str:
    """ "git" when .gitignore applies, "filesystem" when only PRUNE_DIRS do."""
    return "git" if _git_files(Path(root)) is not None else "filesystem"


def list_files(
    root: Path, exclude: list[str] | None = None, skipped: list[str] | None = None
) -> list[str]:
    """Every file under `root` blogus should look at, sorted, relative, POSIX.

    Outside a git work tree .gitignore is not read: only PRUNE_DIRS and
    `exclude` apply. Files whose names can't be represented unambiguously
    (CR/LF, backslashes, undecodable bytes) are left out and appended to
    `skipped`.
    """
    root = Path(root)
    candidates = _git_files(root)
    if candidates is None:
        candidates = _walk_files(root)
    patterns = list(exclude or [])
    result = []
    for rel in candidates:
        parts = rel.split("/")
        if any(p in PRUNE_DIRS for p in parts[:-1]):
            continue
        if patterns and _excluded(rel, patterns):
            continue
        if not valid_member_path(rel):
            if skipped is not None:
                skipped.append(rel)
            continue
        # git lists tracked files that were deleted from the work tree.
        if not (root / rel).is_file():
            continue
        result.append(rel)
    return sorted(set(result))
