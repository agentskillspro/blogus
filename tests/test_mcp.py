"""The MCP server: raw protocol, plus a conformance run with the official mcp client."""

import io
import json
import sys

import pytest

from blogus.interfaces.mcp.server import SUPPORTED_VERSIONS, Server, serve


def talk(root, *messages, allow_llm=False):
    stdin = io.StringIO("".join(json.dumps(m) + "\n" for m in messages))
    stdout = io.StringIO()
    serve(root, allow_llm, stdin=stdin, stdout=stdout)
    return [json.loads(line) for line in stdout.getvalue().splitlines()]


def test_initialize_negotiates_version(project):
    [reply] = talk(
        project,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05"},
        },
    )
    assert reply["result"]["protocolVersion"] == "2024-11-05"
    [reply] = talk(
        project,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "1999-01-01"},
        },
    )
    assert reply["result"]["protocolVersion"] == SUPPORTED_VERSIONS[0]


def test_notifications_get_no_reply_and_unknown_methods_error(project):
    replies = talk(
        project,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "nope"},
    )
    assert [r["id"] for r in replies] == [2]
    assert replies[0]["error"]["code"] == -32601


def test_tool_output_equals_cli_json(project):
    server = Server(project)
    out = server.call({"name": "blogus_scan", "arguments": {}})
    assert out["isError"] is False
    assert out["structuredContent"]["command"] == "scan"
    assert json.loads(out["content"][0]["text"]) == out["structuredContent"]


def test_lock_defaults_to_dry_run(project):
    server = Server(project)
    out = server.call({"name": "blogus_lock", "arguments": {}})
    assert out["structuredContent"]["data"]["written"] is False
    assert not (project / ".blogus/prompts.lock").exists()
    server.call({"name": "blogus_lock", "arguments": {"dry_run": False}})
    assert (project / ".blogus/prompts.lock").exists()


def test_errors_are_tool_errors_not_crashes(project):
    server = Server(project)
    out = server.call({"name": "blogus_verify", "arguments": {}})
    assert out["isError"] is True
    assert out["structuredContent"]["error"]["code"] == "lock_missing"


def test_no_llm_tool_unless_allowed(project):
    assert "blogus_exec" not in [t["name"] for t in Server(project).tools]
    assert "blogus_exec" in [t["name"] for t in Server(project, allow_llm=True).tools]


def test_parse_error(project):
    stdout = io.StringIO()
    serve(project, stdin=io.StringIO("{not json\n"), stdout=stdout)
    assert json.loads(stdout.getvalue())["error"]["code"] == -32700


def test_official_client_can_list_and_call_tools(project):
    mcp = pytest.importorskip("mcp")
    import anyio
    from mcp.client.stdio import StdioServerParameters, stdio_client

    async def main():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "blogus.interfaces.cli.main", "mcp", "--path", str(project)],
        )
        async with stdio_client(params) as (read, write), mcp.ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = {t.name for t in tools.tools}
            assert {"blogus_status", "blogus_verify", "blogus_lock"} <= names
            result = await session.call_tool("blogus_status", {})
            assert not getattr(result, "is_error", getattr(result, "isError", False))
            assert json.loads(result.content[0].text)["command"] == "status"

    anyio.run(main)
