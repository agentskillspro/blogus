"""Shared AgentSkillsPro credentials (the same file serum and other tools use).

    <config dir>/agentskillspro/config.toml     written 0600

blogus reads and writes only the `token`, `workspace_id` and `endpoint` keys
and preserves everything else. Environment:

    ASP_API_URL      API base URL (default https://api.agentskillspro.com)
    ASP_API_KEY      token to use instead of the saved one (CI)
    ASP_CONFIG_DIR   directory holding config.toml instead of the default

A saved token is only sent to the endpoint it was issued for, so pointing
ASP_API_URL at another server never leaks it.
"""

import contextlib
import os
import sys
import tempfile
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

import tomli_w

DEFAULT_API_URL = "https://api.agentskillspro.com"
MANAGED_KEYS = ("token", "workspace_id", "endpoint")


def _env(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


def api_url() -> str:
    return (_env("ASP_API_URL") or DEFAULT_API_URL).rstrip("/")


def platform_config_dir() -> Path:
    """What Rust's dirs::config_dir() returns, so every ASP tool shares one file."""
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    return Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".config"


def config_path() -> Path:
    if _env("ASP_CONFIG_DIR"):
        return Path(_env("ASP_CONFIG_DIR")) / "config.toml"
    return platform_config_dir() / "agentskillspro" / "config.toml"


def load_table() -> dict:
    path = config_path()
    if not path.is_file():
        return {}
    with path.open("rb") as f:
        return tomllib.load(f)


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path.parent, 0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config.", suffix=".tmp")
    try:
        os.chmod(tmp, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def origin(url: str) -> str:
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return f"{parts.scheme}://{(parts.hostname or '').lower()}:{port}"


def saved_token(base: str) -> str | None:
    """The saved token, only if it was issued by `base`."""
    try:
        table = load_table()
    except (OSError, tomllib.TOMLDecodeError):
        return None
    token = table.get("token")
    if not isinstance(token, str) or not token:
        return None
    endpoint = table.get("endpoint")
    issued_by = endpoint if isinstance(endpoint, str) and endpoint else DEFAULT_API_URL
    return token if origin(issued_by) == origin(base) else None


def token(base: str | None = None) -> str | None:
    return _env("ASP_API_KEY") or saved_token(base or api_url())


def token_source(base: str | None = None) -> str | None:
    if _env("ASP_API_KEY"):
        return "env ASP_API_KEY"
    if saved_token(base or api_url()):
        return str(config_path())
    return None


def store(token_value: str, workspace_id: str | None, endpoint: str) -> Path:
    try:
        table = load_table()
    except tomllib.TOMLDecodeError:
        table = {}
    table["token"] = token_value
    table["endpoint"] = endpoint
    if workspace_id:
        table["workspace_id"] = workspace_id
    else:
        table.pop("workspace_id", None)
    path = config_path()
    _write_private(path, tomli_w.dumps(table))
    return path


def clear() -> bool:
    """Forget the saved token. Returns False if there was none."""
    path = config_path()
    try:
        table = load_table()
    except tomllib.TOMLDecodeError:
        return False
    if "token" not in table:
        return False
    for key in MANAGED_KEYS:
        table.pop(key, None)
    if table:
        _write_private(path, tomli_w.dumps(table))
    else:
        path.unlink(missing_ok=True)
    return True
