"""The MCP server object and the shell every tool shares. Tool modules register on `mcp` when imported."""

import functools

from mcp.server.mcpserver import MCPServer
from mcp.server.request_state import RequestStateSecurity
from pydantic import ValidationError

from gatekeeper_tools import __version__
from gatekeeper_tools.model import Refusal, RefusalCode, Refused, ToolResult

# The key lives only in this process, so a client cannot forge an approval carried in request state.
mcp = MCPServer("gatekeeper-tools", version=__version__, request_state_security=RequestStateSecurity.ephemeral())


def refusing(fn):
	"""Turn a `Refused` or a parse error inside a tool into a refusing ToolResult."""

	@functools.wraps(fn)
	def wrapper(*args, **kwargs):
		try:
			return fn(*args, **kwargs)
		except Refused as exc:
			return ToolResult(ok=False, summary=exc.refusal.reason, refusal=exc.refusal)
		except ValidationError as exc:
			reason = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
			return ToolResult(ok=False, summary=reason, refusal=Refusal(code=RefusalCode.bad_input, reason=reason))

	return wrapper


