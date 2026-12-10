"""The git operations blogus needs, through the git CLI (no library dependency).

Everything degrades gracefully outside a git repository: history is empty and
repository facts are None.
"""

import subprocess
from dataclasses import dataclass
from pathlib import Path

SEP = "\x1f"
RECORD = "\x1e"


class GitError(Exception):
    pass


@dataclass
class GitCommit:
    sha: str
    short_sha: str
    author: str
    date: str  # ISO 8601, as git reports it
    subject: str
    patch: str | None = None

    def to_dict(self) -> dict:
        d = {
            "sha": self.sha,
            "short_sha": self.short_sha,
            "author": self.author,
            "date": self.date,
            "subject": self.subject,
        }
        if self.patch is not None:
            d["patch"] = self.patch
        return d


class GitRepo:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else Path.cwd()
        self._root: Path | None = None
        self._checked = False

    def _run(self, args: list[str], check: bool = True) -> str:
        try:
            out = subprocess.run(
                ["git", *args],
                cwd=self.path,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
        except FileNotFoundError as e:
            raise GitError("git is not installed or not on PATH") from e
        except subprocess.TimeoutExpired as e:
            raise GitError(f"git {' '.join(args)} timed out") from e
        if check and out.returncode != 0:
            raise GitError(out.stderr.strip() or f"git {' '.join(args)} failed")
        return out.stdout

    @property
    def root(self) -> Path | None:
        if not self._checked:
            self._checked = True
            try:
                self._root = Path(self._run(["rev-parse", "--show-toplevel"]).strip())
            except GitError:
                self._root = None
        return self._root

    @property
    def is_git_repo(self) -> bool:
        return self.root is not None

    def init(self) -> Path:
        self.path.mkdir(parents=True, exist_ok=True)
        self._run(["init", "-q"])
        self._checked = False
        return self.path

    def history(
        self, rel_paths: list[str], limit: int = 20, patch: bool = False
    ) -> list[GitCommit]:
        """Commits touching any of `rel_paths` (relative to self.path), newest first."""
        if not self.is_git_repo or not rel_paths:
            return []
        fmt = "%x1e" + "%x1f".join(["%H", "%h", "%an", "%aI", "%s"]) + "%x1f"
        args = ["log", f"--format={fmt}", f"-n{limit}"]
        if len(rel_paths) == 1 and (self.path / rel_paths[0]).is_file():
            args.append("--follow")
        if patch:
            args += ["-p", "--no-color", "--no-ext-diff"]
        out = self._run([*args, "--", *rel_paths], check=False)
        commits = []
        for chunk in out.split(RECORD)[1:]:
            parts = chunk.split(SEP, 5)
            if len(parts) < 6:
                continue
            commits.append(
                GitCommit(
                    parts[0],
                    parts[1],
                    parts[2],
                    parts[3],
                    parts[4],
                    patch=parts[5].strip("\n") if patch else None,
                )
            )
        return commits

    def file_at(self, commit: str, rel_path: str) -> str | None:
        try:
            return self._run(["show", f"{commit}:./{rel_path}"])
        except GitError:
            return None

    def branch(self) -> str | None:
        try:
            return self._run(["branch", "--show-current"]).strip() or None
        except GitError:
            return None

    def head(self) -> str | None:
        try:
            return self._run(["rev-parse", "HEAD"]).strip() or None
        except GitError:
            return None

    def is_dirty(self, rel_paths: list[str] | None = None) -> bool:
        try:
            out = self._run(["status", "--porcelain", "--", *(rel_paths or ["."])])
        except GitError:
            return False
        return bool(out.strip())

    def remote_url(self, name: str = "origin") -> str | None:
        """The remote URL with any credentials removed."""
        try:
            url = self._run(["remote", "get-url", name]).strip()
        except GitError:
            return None
        return sanitize_remote(url) if url else None


def sanitize_remote(url: str) -> str:
    """The remote URL without credentials, query or fragment.

    `scheme://user:secret@host/path` loses its user info entirely (an ssh user
    name alone is kept: it is not a secret); scp-style `git@host:path` is kept.
    """
    from urllib.parse import urlsplit, urlunsplit

    url = url.strip()
    if "://" not in url:
        return url  # scp-like or a local path
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    try:
        port = parts.port
    except ValueError:
        port = None
    netloc = host + (f":{port}" if port else "")
    if scheme == "ssh" and parts.username and parts.password is None:
        netloc = f"{parts.username}@{netloc}"
    return urlunsplit((scheme, netloc, parts.path, "", ""))
