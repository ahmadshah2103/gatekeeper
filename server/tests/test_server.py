import hashlib
import json

import mcp.types as t
import pytest
from mcp.client.client import Client, StdioServerParameters

from gatekeeper_tools import __version__
from gatekeeper_tools.server import mcp

PAYLOAD = "Gatekeeper review body"
DIGEST = hashlib.sha256(PAYLOAD.encode()).hexdigest()


def answer(action, content=None):
    async def callback(context, params):
        return t.ElicitResult(action=action, content=content)

    return callback


SERVER_DIR = __import__("pathlib").Path(__file__).parent.parent
STDIO = StdioServerParameters(command="uv", args=["run", "--quiet", "--frozen", "--project", str(SERVER_DIR), "gatekeeper-tools", "serve"])


@pytest.fixture(params=["auto", "legacy", "stdio"])
def target(request):
    """The server in-process on the 2026-07-28 protocol, in-process on the older protocol, and as a real subprocess."""
    if request.param == "stdio":
        return lambda **kw: Client(STDIO, **kw)
    return lambda **kw: Client(mcp, mode=request.param, **kw)


async def call(target, tool, args, **client_kwargs):
    async with target(**client_kwargs) as client:
        result = await client.call_tool(tool, args)
    return result.structured_content or json.loads(result.content[0].text)


async def test_ping_reports_version(target):
    async with target() as client:
        result = await client.call_tool("ping", {})
    assert __version__ in result.content[0].text


async def test_approve_tool_demands_user_interaction():
    async with Client(mcp) as client:
        tools = (await client.list_tools()).tools
    probe = next(tool for tool in tools if tool.name == "approve_probe")
    assert probe.meta["anthropic/requiresUserInteraction"] is True


async def test_accept_with_tick_approves(target):
    out = await call(target, "approve_probe", {"payload": PAYLOAD}, elicitation_callback=answer("accept", {"approve": True}))
    assert out["ok"] is True and out["data"]["payload_sha256"] == DIGEST


async def test_accept_without_tick_refuses(target):
    out = await call(target, "approve_probe", {"payload": PAYLOAD}, elicitation_callback=answer("accept", {"approve": False}))
    assert out["ok"] is False and out["refusal"]["code"] == "not_confirmed"


async def test_decline_refuses(target):
    out = await call(target, "approve_probe", {"payload": PAYLOAD}, elicitation_callback=answer("decline"))
    assert out["ok"] is False and out["refusal"]["code"] == "declined"


async def test_cancel_refuses(target):
    out = await call(target, "approve_probe", {"payload": PAYLOAD}, elicitation_callback=answer("cancel"))
    assert out["ok"] is False and out["refusal"]["code"] == "cancelled"


async def test_client_without_elicitation_refuses(target):
    out = await call(target, "approve_probe", {"payload": PAYLOAD})
    assert out["ok"] is False and out["refusal"]["code"] == "no_elicitation"
