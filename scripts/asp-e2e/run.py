"""End-to-end check of blogus against a local AgentSkillsPro API.

Starts throwaway Postgres and Redis containers, runs the API from a checkout
(default ../api-agentskillspro-com, whatever is checked out there), signs in
by magic link (the console email driver prints the link to the API log),
then drives the blogus CLI through everything that talks to the API:

    login --with-key -, login --wait (device flow), whoami, push --dry-run,
    push (twice: idempotent), verify --against cloud (pass, drift, pass),
    the server's diff and history, another workspace's view (404), no prompt
    text in the database, detached HEAD, ASP_API_KEY without a config file,
    a bad key, and logout keeping other tools' settings.

Needs docker, cargo and uv. Removes its containers when done. Usage:

    uv run python scripts/asp-e2e/run.py [--api-dir PATH] [--keep]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "project"
REMOTE = "https://github.com/acme/blogus-e2e.git"
NAME = f"blogus-e2e-{os.getpid()}"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def sh(*args, check=True, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(args, check=check, text=True, capture_output=True, **kw)


class Api:
    def __init__(self, base: str, log: Path):
        self.base, self.log = base, log

    def call(self, method: str, path: str, token: str | None = None, body=None):
        req = urllib.request.Request(self.base + path, method=method)
        if token:
            req.add_header("authorization", f"Bearer {token}")
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            req.add_header("content-type", "application/json")
        try:
            with urllib.request.urlopen(req, data, timeout=15) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            return e.code, None

    def sign_in(self, email: str) -> str:
        assert self.call("POST", "/v1/auth/magic/request", body={"email": email})[0] == 200
        for _ in range(50):
            links = re.findall(r"auth/callback\?token=([A-Za-z0-9_-]+)", self.log.read_text())
            if links:
                break
            time.sleep(0.1)
        status, body = self.call("POST", "/v1/auth/magic/redeem", body={"token": links[-1]})
        assert status == 200, status
        return body["token"]


class Blogus:
    def __init__(self, env: dict, cwd: Path):
        self.env, self.cwd = env, cwd

    def run(self, *args, stdin: str | None = None, env: dict | None = None, json_out=True):
        cmd = ["uv", "run", "--quiet", "--project", str(ROOT), "blogus", *args]
        if json_out:
            cmd.append("--json")
        p = subprocess.run(
            cmd,
            cwd=self.cwd,
            env={**self.env, **(env or {})},
            input=stdin,
            text=True,
            capture_output=True,
            timeout=120,
        )
        return p.returncode, (json.loads(p.stdout) if json_out else p.stdout)


passed = 0


def check(label: str, cond: bool, detail="") -> None:
    global passed
    if not cond:
        sys.exit(f"FAIL  {label}  {detail}")
    passed += 1
    print(f"ok    {label}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api-dir", type=Path, default=ROOT.parent / "api-agentskillspro-com")
    ap.add_argument("--keep", action="store_true", help="leave containers and temp files")
    a = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="blogus-e2e-"))
    pg, redis, api_port = free_port(), free_port(), free_port()
    containers = [f"{NAME}-pg", f"{NAME}-redis"]
    api_proc = None
    try:
        sh("docker", "run", "-d", "--rm", "--name", containers[0], "-e", "POSTGRES_USER=asp",
           "-e", "POSTGRES_PASSWORD=asp", "-e", "POSTGRES_DB=asp", "-p", f"127.0.0.1:{pg}:5432",
           "postgres:16")  # fmt: skip
        sh("docker", "run", "-d", "--rm", "--name", containers[1],
           "-p", f"127.0.0.1:{redis}:6379", "redis:7-alpine")  # fmt: skip
        print(f"building the API in {a.api_dir} ...")
        sh("cargo", "build", "-q", "-p", "asp-api", cwd=a.api_dir)
        for _ in range(60):
            if (
                sh(
                    "docker", "exec", containers[0], "pg_isready", "-U", "asp", check=False
                ).returncode
                == 0
            ):
                break
            time.sleep(0.5)
        time.sleep(1)

        base = f"http://127.0.0.1:{api_port}"
        log = tmp / "api.log"
        api_env = {
            **os.environ,
            "ASP_ENV": "dev",
            "RUST_LOG": "info",
            "ASP_DATABASE_URL": f"postgres://asp:asp@127.0.0.1:{pg}/asp",
            "ASP_REDIS_URL": f"redis://127.0.0.1:{redis}/0",
            "ASP_API_BIND": f"127.0.0.1:{api_port}",
            "ASP_API_PUBLIC_URL": base,
            "ASP_CONSOLE_URL": "http://localhost:3000",
            "ASP_EMAIL_DRIVER": "console",
            "ASP_ALLOWED_ORIGINS": "http://localhost:3000",
        }
        api_proc = subprocess.Popen(
            [str(a.api_dir / "target" / "debug" / "api")],
            env=api_env,
            stdout=log.open("w"),
            stderr=subprocess.STDOUT,
        )
        api = Api(base, log)
        for _ in range(120):
            if api_proc.poll() is not None:
                sys.exit("API exited:\n" + log.read_text()[-2000:])
            try:
                status, caps = api.call("GET", "/v1/capabilities")
                break
            except OSError:
                time.sleep(0.5)
        check("API advertises blogus_locks", "blogus_locks" in caps["capabilities"])

        session = api.sign_in("blogus-e2e@example.com")
        key = api.call("POST", "/v1/auth/keys", session, {"label": "blogus-e2e"})[1]["secret"]

        project = tmp / "project"
        shutil.copytree(FIXTURE, project)
        cli_env = {k: v for k, v in os.environ.items() if not k.startswith(("ASP_", "CI"))}
        cli_env |= {"ASP_API_URL": base, "ASP_CONFIG_DIR": str(tmp / "cfg"), "NO_COLOR": "1"}
        b = Blogus(cli_env, project)
        git = lambda *args: sh("git", "-c", "user.email=e2e@example.com", "-c", "user.name=e2e",  # noqa: E731
                               *args, cwd=project)  # fmt: skip
        git("init", "-q", "-b", "main")
        git("remote", "add", "origin", REMOTE)
        b.run("lock")
        git("add", "-A")
        git("commit", "-qm", "init")

        # ---- sign in
        code, d = b.run("whoami")
        check("whoami before login: signed out, exit 0", code == 0 and not d["data"]["signed_in"])
        code, d = b.run("login", "--with-key", "-", stdin=key + "\n")
        check("login --with-key - reads the key from stdin", code == 0 and d["ok"], d["error"])
        cfg = Path(d["data"]["config_file"])
        if os.name != "nt":
            check("saved token file is 0600", (cfg.stat().st_mode & 0o777) == 0o600)
        code, d = b.run("whoami")
        check("whoami names the account", d["data"]["email"] == "blogus-e2e@example.com")

        # ---- push and cloud verify
        code, d = b.run("push", "--dry-run")
        check("push --dry-run sends nothing", code == 0 and d["data"]["dry_run"])
        code, first = b.run("push")
        check("push creates a lock", code == 0 and first["data"]["created"], first["error"])
        code, again = b.run("push")
        check(
            "same push again is idempotent",
            again["data"]["id"] == first["data"]["id"] and not again["data"]["created"],
        )
        code, d = b.run("verify", "--against", "cloud")
        check("verify --against cloud passes", code == 0 and d["ok"])

        checklist = project / ".claude/skills/review/references/checklist.md"
        checklist.write_text(checklist.read_text() + "- Ship on Fridays\n")
        b.run("lock")
        git("commit", "-qam", "edit skill")
        code, d = b.run("verify", "--against", "cloud")
        check(
            "cloud verify fails on the changed skill",
            code == 1 and [f["code"] for f in d["findings"]] == ["cloud.changed"],
            d["findings"],
        )
        code, second = b.run("push")
        check("pushing the new lock", code == 0 and second["data"]["created"])
        code, d = b.run("verify", "--against", "cloud")
        check("cloud verify passes again", code == 0)

        sid = second["data"]["id"]
        status, diff = api.call("GET", f"/v1/blogus/locks/{sid}/diff", key)
        check(
            "server diff names the changed skill file",
            status == 200
            and diff["from"]["id"] == first["data"]["id"]
            and diff["changes"][0]["files"]["changed"] == ["references/checklist.md"],
        )
        q = "?remote=" + urllib.request.quote(REMOTE, safe="")
        status, hist = api.call("GET", "/v1/blogus/locks" + q, key)
        check(
            "history is newest first",
            [h["id"] for h in hist["locks"]] == [sid, first["data"]["id"]],
        )

        # ---- privacy and isolation
        other = api.sign_in("other-e2e@example.com")
        for path in (f"/v1/blogus/locks/{sid}", f"/v1/blogus/locks/{sid}/diff",
                     f"/v1/blogus/locks/latest{q}&branch=main"):  # fmt: skip
            check(f"another workspace gets 404 for {path.split('?')[0]}",
                  api.call("GET", path, other)[0] == 404)  # fmt: skip
        stored = sh("docker", "exec", containers[0], "psql", "-U", "asp", "-d", "asp", "-tAc",
                    "select string_agg(lock::text, ' ') from blogus_locks").stdout  # fmt: skip
        lines = {
            line.strip()
            for p in project.rglob("*")
            if p.is_file() and ".git" not in p.parts and ".blogus" not in p.parts
            for line in p.read_text(errors="ignore").splitlines()
            if len(line.strip()) >= 15
        }
        leaked = [line for line in lines if line in stored]
        check(f"no prompt text stored ({len(lines)} content lines checked)", not leaked, leaked[:3])

        # ---- detached HEAD keeps its own baseline
        git("checkout", "-q", "--detach", "HEAD~1")
        code, d = b.run("push")
        check("detached push records no branch", code == 0 and d["data"]["repo"]["branch"] is None)
        code, d = b.run("verify", "--against", "cloud")
        check(
            "detached verify compares the detached push", code == 0 and d["data"]["branch"] is None
        )
        git("checkout", "-q", "main")
        code, d = b.run("verify", "--against", "cloud")
        check("main still compares main's push", d["data"]["pushed_id"] == sid)

        # ---- CI, bad key, device flow, logout
        ci = {"ASP_API_KEY": key, "ASP_CONFIG_DIR": str(tmp / "cfg-ci")}
        code, d = b.run("verify", "--against", "cloud", env=ci)
        check("ASP_API_KEY works without a config file", code == 0)
        code, d = b.run("push", env={**ci, "ASP_API_KEY": "aspk_bogus"})
        check(
            "a bad key is a sign-in error, exit 2",
            code == 2 and d["error"]["code"] == "not_signed_in",
        )

        dev_env = {**cli_env, "ASP_CONFIG_DIR": str(tmp / "cfg-device")}
        dev = subprocess.Popen(
            ["uv", "run", "--quiet", "--project", str(ROOT), "blogus", "login", "--wait", "--json"],
            cwd=project, env=dev_env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )  # fmt: skip
        user_code = None
        for line in dev.stderr:
            m = re.search(r"enter ([A-Z0-9-]+)", line)
            if m:
                user_code = m.group(1)
                break
        status, _ = api.call("POST", "/v1/auth/device/approve", session, {"user_code": user_code})
        out, _ = dev.communicate(timeout=60)
        check(
            "device login completes once approved",
            status == 200 and dev.returncode == 0 and json.loads(out)["ok"],
        )

        cfg.write_text('theme = "dark"\n' + cfg.read_text())
        code, d = b.run("logout")
        check(
            "logout removes the token, keeps other settings",
            code == 0 and cfg.read_text().strip() == 'theme = "dark"',
            cfg.read_text(),
        )
        print(f"\n{passed} checks passed against {a.api_dir}")
    finally:
        if api_proc:
            api_proc.terminate()
            try:
                api_proc.wait(timeout=20)  # the API drains connections first
            except subprocess.TimeoutExpired:
                api_proc.kill()
        if not a.keep:
            for c in containers:
                sh("docker", "rm", "-f", c, check=False)
            shutil.rmtree(tmp, ignore_errors=True)
        else:
            print(f"kept {tmp} and containers {containers}")


if __name__ == "__main__":
    main()
