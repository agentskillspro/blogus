"""blogus as an MCP server (stdio, newline-delimited JSON-RPC 2.0).

    claude mcp add blogus -- uvx blogus mcp

Tools return the same JSON envelope as `blogus <command> --json`, as text and
as structuredContent. Nothing here calls a model provider unless the server
was started with --allow-llm, and only blogus_lock with dry_run=false writes.
"""

import json
import sys
import traceback
from collections.abc import Callable
from pathlib import Path

from blogus import __version__
from blogus.application import operations as ops
from blogus.application.result import Result, error_envelope
from blogus.config import KINDS
from blogus.shared.exceptions import BlogusError

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

PATH_PROP = {
    "path": {
        "type": "string",
        "description": "Project directory, absolute or relative to where the server started. Default: that directory.",
    }
}

INSTRUCTIONS = (
    "blogus tracks the prompts a repo ships (.prompt files, SKILL.md skills, CLAUDE.md/AGENTS.md and "
    "other agent instruction files, LLM calls in code) in .blogus/prompts.lock. Use blogus_status first. "
    "blogus_verify says what changed since the lock; blogus_diff shows the changes; after the user "
    "agrees the changes are intended, blogus_lock with dry_run=false records them."
)


def _tool(name, description, props=None, required=None, read_only=True, idempotent=True):
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": {**(props or {}), **PATH_PROP},
            "required": required or [],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": read_only,
            "idempotentHint": idempotent,
            "openWorldHint": False,
        },
    }


TOOLS = [
    _tool(
        "blogus_status",
        "Summary of the project: what prompts exist, whether a lock exists, and what changed.",
    ),
    _tool(
        "blogus_scan",
        "Every prompt in the project with its sha256: .prompt files, skills, agent instruction files, "
        "LLM calls in code.",
        {"kinds": {"type": "array", "items": {"type": "string", "enum": list(KINDS)}}},
    ),
    _tool(
        "blogus_verify",
        "Compare the project with .blogus/prompts.lock. ok=false lists each change.",
    ),
    _tool(
        "blogus_diff",
        "Unified diffs of locked prompts that changed since prompts.lock was last committed.",
        {"ref": {"type": "string", "description": "Only this prompt/skill (name, path or id)."}},
    ),
    _tool(
        "blogus_show",
        "One prompt, skill, instruction file or LLM call with its content, hash and lock state.",
        {"ref": {"type": "string", "description": "Name, path or id from blogus_scan."}},
        ["ref"],
    ),
    _tool(
        "blogus_render",
        "Fill a .prompt file's {{variables}}; returns the messages. Does not call a model.",
        {
            "name": {"type": "string"},
            "vars": {
                "type": "object",
                "additionalProperties": {"type": ["string", "number", "boolean"]},
            },
        },
        ["name"],
    ),
    _tool(
        "blogus_check",
        "Find broken .prompt files, skills without front matter and stale @blogus markers.",
        {"strict": {"type": "boolean", "default": False}},
    ),
    _tool(
        "blogus_lock",
        "Record current prompt hashes in .blogus/prompts.lock. dry_run (default true) only reports what would "
        "change; set dry_run=false to write, after the user confirms the changes are intended.",
        {"dry_run": {"type": "boolean", "default": True}},
        read_only=False,
    ),
]

EXEC_TOOL = _tool(
    "blogus_exec",
    "Run a .prompt file against a model provider and return the response. Sends the prompt off this machine "
    "and costs money: ask the user first.",
    {
        "name": {"type": "string"},
        "vars": {
            "type": "object",
            "additionalProperties": {"type": ["string", "number", "boolean"]},
        },
        "model": {"type": "string"},
    },
    ["name"],
    read_only=True,
    idempotent=False,
)


class Server:
    def __init__(self, root: Path, allow_llm: bool = False):
        self.root = Path(root).resolve()
        self.allow_llm = allow_llm
        self.tools = TOOLS + ([EXEC_TOOL] if allow_llm else [])
        self.handlers: dict[str, Callable[[dict], Result]] = {
            "blogus_status": lambda a: ops.status(self._cfg(a)),
            "blogus_scan": lambda a: ops.scan_op(self._cfg(a), tuple(a.get("kinds") or ()) or None),
            "blogus_verify": lambda a: ops.verify(self._cfg(a)),
            "blogus_diff": lambda a: ops.diff(self._cfg(a), a.get("ref")),
            "blogus_show": lambda a: ops.show(self._cfg(a), a["ref"]),
            "blogus_render": lambda a: ops.render(
                self._cfg(a), a["name"], _str_dict(a.get("vars"))
            ),
            "blogus_check": lambda a: ops.check(self._cfg(a), a.get("strict") is True),
            # Only an explicit boolean false writes.
            "blogus_lock": lambda a: ops.lock(
                self._cfg(a), "write" if a.get("dry_run", True) is False else "dry-run"
            ),
        }
        if allow_llm:
            from blogus.application import llm_ops

            self.handlers["blogus_exec"] = lambda a: llm_ops.exec_prompt(
                self._cfg(a),
                a["name"],
                _str_dict(a.get("vars")),
                a.get("model"),
                notify=lambda message: print(f"blogus: {message}", file=sys.stderr, flush=True),
            )

    def _cfg(self, args: dict):
        path = args.get("path")
        target = (
            self.root
            if not path
            else (Path(path) if Path(path).is_absolute() else self.root / path)
        )
        return ops.project(target)

    def handle(self, msg: dict) -> dict | None:
        method = msg.get("method")
        mid = msg.get("id")
        if "id" not in msg:  # notification: never answered
            return None
        if not isinstance(method, str):
            return _err(mid, -32600, "invalid request: method must be a string")
        params = msg.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return _err(mid, -32602, "params must be an object")
        try:
            if method == "initialize":
                requested = params.get("protocolVersion")
                version = requested if requested in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
                return _ok(
                    mid,
                    {
                        "protocolVersion": version,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "blogus", "title": "blogus", "version": __version__},
                        "instructions": INSTRUCTIONS,
                    },
                )
            if method == "ping":
                return _ok(mid, {})
            if method == "tools/list":
                return _ok(mid, {"tools": self.tools})
            if method == "tools/call":
                return _ok(mid, self.call(params))
            if method in ("resources/list", "prompts/list"):
                return _ok(mid, {method.split("/")[0]: []})
            return _err(mid, -32601, f"method not found: {method}")
        except _InvalidParams as e:
            return _err(mid, -32602, str(e))
        except Exception as e:  # one bad request must not stop the server
            traceback.print_exc(file=sys.stderr)
            return _err(mid, -32603, f"internal error: {type(e).__name__}")

    def call(self, params: dict) -> dict:
        name = params.get("name")
        args = params.get("arguments")
        args = {} if args is None else args
        if not isinstance(name, str) or name not in self.handlers:
            raise _InvalidParams(f"unknown tool: {name!r}")
        if not isinstance(args, dict):
            raise _InvalidParams("arguments must be an object")
        tool = next(t for t in self.tools if t["name"] == name)
        _check_args(name, tool["inputSchema"], args)
        command = name.removeprefix("blogus_")
        try:
            doc = self.handlers[name](args).envelope()
            is_error = False
        except BlogusError as e:
            doc, is_error = error_envelope(command, e.to_dict()), True
        except Exception as e:  # never kill the server on one bad call
            doc = error_envelope(
                command, {"code": "internal", "message": f"{type(e).__name__}: {e}", "next": []}
            )
            is_error = True
            traceback.print_exc(file=sys.stderr)
        text = json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False)
        return {
            "content": [{"type": "text", "text": text}],
            "structuredContent": doc,
            "isError": is_error,
        }


class _InvalidParams(Exception):
    pass


def _check_args(tool: str, schema: dict, args: dict) -> None:
    """Enforce the tool's input schema: known keys, required keys, JSON types."""
    props = schema["properties"]
    unknown = sorted(set(args) - set(props))
    if unknown:
        raise _InvalidParams(f"{tool}: unknown argument {unknown[0]!r}")
    missing = [r for r in schema["required"] if r not in args]
    if missing:
        raise _InvalidParams(f"{tool} needs {', '.join(missing)}")
    for key, value in args.items():
        spec = props[key]
        kind = spec.get("type")
        ok = {
            "string": isinstance(value, str),
            "boolean": isinstance(value, bool),
            "array": isinstance(value, list) and all(isinstance(v, str) for v in value),
            "object": isinstance(value, dict)
            and all(isinstance(v, (str, int, float, bool)) for v in value.values()),
        }.get(kind, True)
        if not ok:
            raise _InvalidParams(f"{tool}: {key} must be a {kind}")
        enum = spec.get("items", {}).get("enum") if kind == "array" else None
        if enum and any(v not in enum for v in value):
            raise _InvalidParams(f"{tool}: {key} values must be among {', '.join(enum)}")


def _str_dict(value) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise _InvalidParams("vars must be an object of strings")
    return {str(k): str(v) for k, v in value.items()}


def _ok(mid, result) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _err(mid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def serve(root: Path, allow_llm: bool = False, stdin=None, stdout=None) -> None:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    server = Server(root, allow_llm)
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            reply = _err(None, -32700, "parse error")
        else:
            if isinstance(msg, list):
                replies = [r for r in (server.handle(m) for m in msg if isinstance(m, dict)) if r]
                if replies:
                    stdout.write(json.dumps(replies) + "\n")
                    stdout.flush()
                continue
            reply = (
                server.handle(msg)
                if isinstance(msg, dict)
                else _err(None, -32600, "invalid request")
            )
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()
