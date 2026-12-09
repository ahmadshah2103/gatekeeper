"""The machine check."""

from gatekeeper_tools import doctor as checks
from gatekeeper_tools.app import mcp, refusing
from gatekeeper_tools.model import ToolResult


@mcp.tool()
@refusing
def doctor() -> ToolResult:
	"""Check this machine: per outside tool ok, missing (with the command that installs it), unsupported on this OS,
	checksum_failed or broken; Docker; the disk against its caps; and cached tools that drifted from tools.lock.json.

	It reads only and downloads nothing. Installing is a person's step: `gatekeeper-tools install <tool>`.
	"""
	report = checks.doctor()
	return ToolResult(ok=True, summary=checks.summary(report), data=report)
