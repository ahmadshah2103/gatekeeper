"""`/gatekeeper-setup` step 5: prove a written profile works with a smoke run through the review tools."""

from gatekeeper_tools import validate
from gatekeeper_tools.app import mcp, refusing
from gatekeeper_tools.model import ToolResult


@mcp.tool()
@refusing
def setup_validate(workspace: str, repo: str, pr: int | None = None) -> ToolResult:
	"""Smoke-run one repo's profile: config, adapters, a run, DB and migrate, seed, build and start, health, login as each actor,
	the gate control, and a route listing, then teardown, which always runs.

	This runs the repo's own install, build, migrate and seed commands. With pr, the run builds that PR's head; without, the
	base branch tip. Stops at the first failing step and names the profile field to change. When the configured seed fails, it
	tries rung 3 (db.seed.signup) and then rung 4 (the profile's seed/drafted.sql) and reports which rung seeded. The full
	report, every step with its status, timing and fix-it, goes to a file.
	"""
	report, art = validate.validate(workspace, repo, pr)
	bad = next((x for x in report.steps if x.status == "fail"), None)
	warns = sum(x.status == "warn" for x in report.steps)
	if bad:
		summary = f"FAIL at step {bad.n} {bad.name}: {bad.detail[:300]}. Fix: {bad.fix}" + (f" (field {bad.field})" if bad.field else "")
	else:
		summary = f"PASS {len(report.steps)} steps" + (f", {warns} warning(s)" if warns else "")
	return ToolResult(ok=True, summary=summary, data=report.model_dump(mode="json"), artifacts=[art])
