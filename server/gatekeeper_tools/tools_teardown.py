"""Tools that end runs and clean up the machine."""

from gatekeeper_tools import registry, teardown
from gatekeeper_tools.app import mcp, refusing
from gatekeeper_tools.model import ToolResult


@mcp.tool()
@refusing
def run_teardown(run: str) -> ToolResult:
	"""End a run: stop its processes by recorded group, remove its containers and databases and worktrees, and mark it torn down.

	Proofs, logs and the ledger stay in the run folder. Safe to call again; each call checks what is left.
	"""
	report = teardown.teardown(registry.get(run))
	failed = [name for name, ok in report["checks"].items() if not ok]
	summary = f"torn down; folder {report['folder_bytes'] // 2**20} MiB" if report["ok"] else f"torn down with problems: {', '.join(failed)}"
	return ToolResult(ok=True, summary=summary, data=report)


@mcp.tool()
@refusing
def gc(keep: int = 10, artifact_days: int = 14) -> ToolResult:
	"""Clean up across runs: dead process rows, containers of ended or unknown runs, stale worktree records, artifacts older than
	artifact_days, and torn-down run folders beyond the newest `keep`. Never touches an active run."""
	report = teardown.gc(keep, artifact_days)
	return ToolResult(ok=True, summary=f"gc: home {report['home_bytes'] // 2**20} MiB, runs {report['runs_bytes'] // 2**20} MiB", data=report)
