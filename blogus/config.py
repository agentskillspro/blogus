"""Project settings: where the project is and what .blogus/config.yaml says.

Reading settings has no side effects: nothing is created, no .env is loaded.
Every resolved value remembers where it came from so `blogus config` can say.
"""

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .shared.exceptions import InvalidInput

BLOGUS_DIR = ".blogus"
CONFIG_FILE = "config.yaml"
LOCK_FILE = "prompts.lock"

# The model `exec` and `compare` fall back to, and the judge for `analyze` and
# `test`. One place, overridable per project, per prompt and per call.
DEFAULT_MODEL = "anthropic/claude-sonnet-5-5"

KINDS = ("prompt-file", "skill", "agent-instructions", "code")

CONFIG_TEMPLATE = """\
# blogus settings. Reference: https://blogus.agentskillspro.com/docs/cli-reference/#configuration

# Models for the commands that call a provider (exec, compare, analyze, test).
# Any LiteLLM model id. BLOGUS_MODEL / BLOGUS_JUDGE_MODEL override these.
model:
  default: {model}
  judge: {model}

scan:
  # Paths (globs, or folders ending in /) blogus should not look at.
  # .gitignore is already respected.
  exclude: []

lock:
  # What `blogus lock` records and `blogus verify` checks.
  kinds: [prompt-file, skill, agent-instructions, code]
"""


@dataclass
class Setting:
    value: object
    source: str  # "flag", "env BLOGUS_MODEL", ".blogus/config.yaml", "default"


@dataclass
class Config:
    root: Path
    initialized: bool
    model: Setting
    judge: Setting
    exclude: list[str] = field(default_factory=list)
    kinds: tuple[str, ...] = KINDS
    file: dict = field(default_factory=dict)

    @property
    def blogus_dir(self) -> Path:
        return self.root / BLOGUS_DIR

    @property
    def lock_path(self) -> Path:
        return self.root / BLOGUS_DIR / LOCK_FILE

    @property
    def config_path(self) -> Path:
        return self.root / BLOGUS_DIR / CONFIG_FILE


def _git_root(start: Path) -> Path | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=start,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return Path(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip() else None


def find_root(start: Path | None = None) -> Path:
    """The project: nearest folder with .blogus/, else the git root, else `start`."""
    start = Path(start or Path.cwd()).resolve()
    if start.is_file():
        start = start.parent
    for candidate in (start, *start.parents):
        if (candidate / BLOGUS_DIR).is_dir():
            return candidate
    return _git_root(start) or start


def _env(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


def load_config(root: Path) -> Config:
    root = Path(root)
    path = root / BLOGUS_DIR / CONFIG_FILE
    data: dict = {}
    if path.is_file():
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as e:
            raise InvalidInput(
                f"{BLOGUS_DIR}/{CONFIG_FILE} is not valid YAML: {e}",
                next=[f"fix {BLOGUS_DIR}/{CONFIG_FILE}, or recreate it with: blogus init --force"],
                code="config_invalid",
            ) from e
        if not isinstance(data, dict):
            raise InvalidInput(
                f"{BLOGUS_DIR}/{CONFIG_FILE} must be a YAML mapping",
                next=["blogus init --force"],
                code="config_invalid",
            )

    model_section = data.get("model") if isinstance(data.get("model"), dict) else {}

    def resolve(env_name: str, key: str) -> Setting:
        if _env(env_name):
            return Setting(_env(env_name), f"env {env_name}")
        if model_section.get(key):
            return Setting(str(model_section[key]), f"{BLOGUS_DIR}/{CONFIG_FILE}")
        return Setting(DEFAULT_MODEL, "default")

    scan = data.get("scan") if isinstance(data.get("scan"), dict) else {}
    lock = data.get("lock") if isinstance(data.get("lock"), dict) else {}
    exclude = [str(p) for p in (scan.get("exclude") or [])]
    kinds = tuple(lock.get("kinds") or KINDS)
    unknown = [k for k in kinds if k not in KINDS]
    if unknown:
        raise InvalidInput(
            f"lock.kinds has unknown kind(s): {', '.join(unknown)} (known: {', '.join(KINDS)})",
            next=[f"edit {BLOGUS_DIR}/{CONFIG_FILE}"],
            code="config_invalid",
        )

    return Config(
        root=root,
        initialized=(root / BLOGUS_DIR).is_dir(),
        model=resolve("BLOGUS_MODEL", "default"),
        judge=resolve("BLOGUS_JUDGE_MODEL", "judge"),
        exclude=exclude,
        kinds=kinds,
        file=data,
    )
