"""Optional AgentSkillsPro account: sign in, and keep lock history in the cloud.

`push` uploads prompts.lock (hashes, paths, names, line numbers; never prompt text) with the
repository it came from, so you can see when each prompt or skill changed
across branches and repos, and `verify --against cloud` can check a checkout
against what was last pushed.
"""

import time
from collections.abc import Callable

from blogus import __version__
from blogus.application.operations import _load_lock, verify
from blogus.application.result import Finding, Result
from blogus.config import BLOGUS_DIR, LOCK_FILE, Config
from blogus.domain.services import hashing, lockfile
from blogus.domain.services.detection_engine import scan
from blogus.infrastructure.asp import config as asp
from blogus.infrastructure.git.repo import GitRepo
from blogus.shared.exceptions import ApiError, InvalidInput, NeedsConfirmation, NotSignedIn

CAPABILITY = "blogus_locks"


def AspClient(*args, **kwargs):  # noqa: N802 - imported lazily: httpx is only needed here
    from blogus.infrastructure.asp.client import AspClient as _Client

    return _Client(*args, **kwargs)


def _client(require_token: bool = True):
    base = asp.api_url()
    token = asp.token(base)
    if require_token and not token:
        raise NotSignedIn(
            f"not signed in to {base}", next=["blogus login", "or set ASP_API_KEY (CI)"]
        )
    return AspClient(base, token)


def login(
    api_key: str | None,
    interactive: bool,
    wait: bool,
    notify: Callable[[str], None],
    sleep=time.sleep,
    clock=time.monotonic,
) -> Result:
    base = asp.api_url()
    if api_key:
        with AspClient(base, api_key) as client:
            session = client.session()
        path = asp.store(api_key, session.get("workspace_id"), base)
        return Result(
            "login",
            {
                "api_url": base,
                "workspace_id": session.get("workspace_id"),
                "email": session.get("email"),
                "config_file": str(path),
            },
            [],
            [],
        )
    if not interactive and not wait:
        raise NeedsConfirmation(
            "login needs someone to approve it in a browser; there is no terminal here",
            next=[
                "set ASP_API_KEY (an aspk_ key from the console)",
                "printf '%s' \"$KEY\" | blogus login --with-key -",
                "blogus login --wait  # print the code and wait for approval",
            ],
        )
    with AspClient(base, None) as anon:
        start = anon.device_start()
        notify(
            f"To connect blogus to AgentSkillsPro, open {start.verification_uri} and enter {start.user_code}"
        )
        notify("Waiting for approval (Ctrl-C to cancel)...")
        deadline = clock() + start.expires_in
        interval = max(1, start.interval)
        while True:
            if clock() >= deadline:
                raise ApiError(
                    "the code expired before it was approved", next=["blogus login"], code="expired"
                )
            sleep(interval)
            state, body = anon.device_poll(start.device_code)
            if state == "granted":
                token = body.get("token")
                if not isinstance(token, str) or not token:
                    raise ApiError(
                        "the server granted the login but sent no token", code="bad_response"
                    )
                break
            if state == "slow_down":
                interval += 5
            elif state == "denied":
                raise ApiError("the login was denied", next=["blogus login"], code="denied")
            elif state == "expired":
                raise ApiError("the code expired", next=["blogus login"], code="expired")
            elif state == "error":
                raise ApiError(
                    "the server rejected the login poll", next=["blogus login"], code="server"
                )
    with AspClient(base, token) as client:
        try:
            session = client.session()
        except ApiError:
            session = {"workspace_id": body.get("workspace_id")}
    path = asp.store(token, session.get("workspace_id") or body.get("workspace_id"), base)
    return Result(
        "login",
        {
            "api_url": base,
            "workspace_id": session.get("workspace_id"),
            "email": session.get("email"),
            "config_file": str(path),
        },
        [],
        [],
    )


def logout() -> Result:
    removed = asp.clear()
    nxt = ["revoke the key in the AgentSkillsPro console if it may have leaked"] if removed else []
    return Result("logout", {"removed": removed, "config_file": str(asp.config_path())}, [], nxt)


def whoami() -> Result:
    base = asp.api_url()
    token = asp.token(base)
    if not token:
        return Result("whoami", {"signed_in": False, "api_url": base}, [], ["blogus login"])
    with AspClient(base, token) as client:
        session = client.session()
    return Result(
        "whoami",
        {
            "signed_in": True,
            "api_url": base,
            "token_source": asp.token_source(base),
            "workspace_id": session.get("workspace_id"),
            "email": session.get("email"),
            "principal": session.get("principal"),
        },
        [],
        [],
    )


def _repo_facts(cfg: Config) -> dict:
    repo = GitRepo(cfg.root)
    if not repo.is_git_repo:
        raise InvalidInput(
            "push needs a git repository (lock history is kept per repo and branch)",
            next=["git init"],
            code="not_a_git_repo",
        )
    remote = repo.remote_url()
    if not remote:
        raise InvalidInput(
            "this repository has no `origin` remote to identify it by",
            next=["git remote add origin <url>"],
            code="no_remote",
        )
    return {
        "remote": remote,
        "branch": repo.branch(),
        "commit": repo.head(),
        "dirty": repo.is_dirty([f"{BLOGUS_DIR}/{LOCK_FILE}"]),
    }


def push(cfg: Config, dry_run: bool = False) -> Result:
    checked = verify(cfg)
    lk = _load_lock(cfg)
    if lk.is_legacy:
        raise InvalidInput(
            "prompts.lock is version 1; push needs version 2",
            next=[cfg.cmd("lock")],
            code="lock_v1",
        )
    if checked.exit_code:
        checked.command = "push"
        checked.findings.insert(
            0,
            Finding(
                "push.refused",
                "error",
                "prompts.lock does not match the project; not pushing a lock that is wrong",
                next=cfg.cmd("lock"),
            ),
        )
        return checked
    # Upload what blogus derives from the files, never the editable lock text:
    # if the committed lock's entries differ from that, refuse.
    fresh = lockfile.build(scan(cfg.root, cfg.kinds, cfg.exclude).artifacts)

    def identity(entries: dict) -> dict:  # what was approved; spans move with unrelated edits
        return {k: {f: v for f, v in e.items() if f != "span"} for k, e in entries.items()}

    if identity(fresh["entries"]) != identity(lk.entries):
        finding = Finding(
            "push.refused",
            "error",
            "prompts.lock has entries blogus didn't write (edited by hand, or by another blogus version)",
            next=cfg.cmd("lock"),
        )
        return Result("push", {}, [finding], [cfg.cmd("lock")])
    # The API's limits (asp-blogus): refuse here with a clear message rather than upload and fail.
    too_big = (
        len(fresh["entries"]) > 5000
        or len(hashing.canonical_json(fresh)) > 1_000_000
        or any(len(e.get("files", {})) > 2000 for e in fresh["entries"].values())
    )
    if too_big:
        raise InvalidInput(
            "prompts.lock is larger than AgentSkillsPro accepts (5,000 entries, 2,000 files per skill, 1 MB)",
            next=["exclude generated folders with scan.exclude in .blogus/config.yaml"],
            code="lock_too_large",
        )
    payload = {
        "lock": fresh,
        "lock_sha256": hashing.json_sha256(fresh),
        "repo": _repo_facts(cfg),
        "client": f"blogus/{__version__}",
    }
    summary = {
        "entries": len(lk.entries),
        "lock_sha256": payload["lock_sha256"],
        "repo": payload["repo"],
        "uploads": "paths, hashes, names and line numbers from prompts.lock, plus remote, branch and commit; no prompt text",
    }
    if dry_run:
        return Result("push", {"dry_run": True, **summary}, [], [cfg.cmd("push")])
    with _client() as client:
        client.require(CAPABILITY)
        resp = client.push_lock(payload, payload["lock_sha256"])
    return Result(
        "push",
        {
            "dry_run": False,
            **summary,
            "id": resp.get("id"),
            "url": resp.get("url"),
            "created": resp.get("created"),
        },
        [],
        [],
    )


def verify_cloud(cfg: Config) -> Result:
    """Check the files against prompts.lock, then the lock against the last push."""
    local = verify(cfg)
    if local.exit_code:
        local.findings.insert(
            0,
            Finding(
                "cloud.local-drift",
                "error",
                "the project does not match its own prompts.lock; fix that first",
                next=cfg.cmd("diff"),
            ),
        )
        return local
    lk = _load_lock(cfg)
    facts = _repo_facts(cfg)
    with _client() as client:
        client.require(CAPABILITY)
        remote = client.latest_lock(facts["remote"], facts["branch"])
    pushed = (remote.get("lock") or {}).get("entries") or {}
    mine = lk.entries if not lk.is_legacy else {}
    findings = []
    for key in sorted(pushed.keys() | mine.keys()):
        a, b = pushed.get(key), mine.get(key)
        if a is None:
            findings.append(
                Finding(
                    "cloud.added",
                    "error",
                    f"{key} is locked here but not in the pushed lock",
                    path=b.get("path"),
                    kind=b.get("kind"),
                    next=cfg.cmd("push"),
                )
            )
        elif b is None:
            findings.append(
                Finding(
                    "cloud.removed",
                    "error",
                    f"{key} is in the pushed lock but not locked here",
                    path=a.get("path"),
                    kind=a.get("kind"),
                )
            )
        elif a.get("sha256") != b.get("sha256"):
            findings.append(
                Finding(
                    "cloud.changed",
                    "error",
                    f"{key} differs from the pushed lock",
                    path=b.get("path"),
                    kind=b.get("kind"),
                )
            )
    data = {
        "remote": facts["remote"],
        "branch": facts["branch"],
        "pushed_id": remote.get("id"),
        "pushed_at": remote.get("created_at"),
        "pushed_commit": (remote.get("repo") or {}).get("commit"),
    }
    return Result("verify", data, findings, [cfg.cmd("push")] if findings else [])
