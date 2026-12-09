"""Tools that drive outside test tools at a run's live servers: Schemathesis, the UX grid, and Bombadil.

Each writes its logs, reports and screenshots under the run folder and returns counts, flags and candidates. Candidates
are ungraded: a helper replays one before it records a finding.
"""

from gatekeeper_tools import apifuzz, bombadil, registry, uxgrid
from gatekeeper_tools.app import mcp, refusing
from gatekeeper_tools.config import load_workspace
from gatekeeper_tools.model import RefusalCode, Refused, RunState, ToolResult

LIVE_STATES = (RunState.built, RunState.healthy, RunState.helpers)
SIDES = ("head", "base")


@mcp.tool()
@refusing
def run_schemathesis(run: str, target: str | None = None, budget: int = 300, max_examples: int = 25, paid_ops: list[str] | None = None,
	actor: str | None = None) -> ToolResult:
	"""Fuzz the operations the PR adds or changes with Schemathesis, against one of the run's live backends.

	The head and base OpenAPI documents come from the app's adapter (fastapi, openapi_only). Only new and changed operations
	are fuzzed; with none, it returns nothing_to_fuzz, which is not a pass. target names a live server as http_as does and
	defaults to the first backend. Generated requests write data: pass a scratch target (scratch_up) to keep them out of the
	shared DB. budget is seconds of fuzzing. Every built-in check runs, signed in as actor (default: the first role that is
	not the free or other-tenant actor). Two more checks replay requests: paid_ops (`METHOD /path` as the schema writes
	them) must refuse the free actor, and a GET with a path parameter must not serve the other tenant the same body.
	Returns SCH-n candidates, one per operation and failed check, with Schemathesis's reproduce command.
	"""
	if not 1 <= budget <= 3600 or not 1 <= max_examples <= 1000:
		raise Refused(RefusalCode.bad_input, "budget must be 1 to 3600 seconds and max_examples 1 to 1000")
	current = registry.require(run, *LIVE_STATES)
	data, arts = apifuzz.fuzz(current, load_workspace(current.workspace), target, budget, max_examples, paid_ops or [], actor)
	if data.get("nothing_to_fuzz"):
		return ToolResult(ok=True, summary=f"nothing to fuzz: no new or changed operation on {data['target']}", data=data, artifacts=arts)
	summary = f"{len(data['fuzzed'])} operation(s) fuzzed on {data['target']}, {data['cases']} cases: {len(data['candidates'])} SCH candidate(s)"
	return ToolResult(ok=True, summary=summary, data=data, artifacts=arts)


@mcp.tool()
@refusing
def ux_grid(run: str, side: str = "head", actor: str | None = None, routes: list[str] | None = None, params: dict[str, str] | None = None,
	app: str | None = None) -> ToolResult:
	"""Screenshot every frontend page at each of the app's ux.viewports (light, plus dark when ux.dark_mode), and flag what each shot shows.

	Pages come from ux.routes_file or the frontend adapter's routes, read from the side's checkout; routes replaces them with
	your own paths. params fills `{name}` segments; a page left with one is skipped and listed. Per shot: HTTP status,
	horizontal overflow, console errors and failed requests; axe (WCAG A and AA) runs per page and theme at 1440, or the
	widest viewport. actor signs in through the run's backend (default: its first role, or anon with no login). Refuses
	when the frontend at that side is not up and healthy. Screenshots, manifest.json and index.md go to the run folder.
	"""
	if side not in SIDES:
		raise Refused(RefusalCode.bad_input, f"side must be one of {SIDES}")
	current = registry.require(run, *LIVE_STATES)
	data, arts = uxgrid.shoot(current, load_workspace(current.workspace), side, app, actor, routes, params or {})
	counts = ", ".join(f"{k.replace('_', ' ')} {n}" for k, n in data["counts"].items())
	summary = f"{data['shots']} shots of {len(data['pages'])} page(s) at {side} as {data['actor']}: {counts}; {len(data['skipped'])} page(s) skipped"
	return ToolResult(ok=True, summary=summary, data=data, artifacts=arts)


@mcp.tool()
@refusing
def run_bombadil(run: str, backend: str, actor: str | None = None, path: str = "/", width: int = 320, height: int = 640, seconds: int = 120,
	app: str | None = None) -> ToolResult:
	"""Explore a scratch copy of the frontend with Bombadil's random clicks and properties, and return BOMB-n candidates.

	Off unless the frontend repo's config sets tools.bombadil. backend must be a scratch backend from scratch_up
	(`scratch:<tag>`), because the clicks write data. The tool starts the head build's frontend again on a new port,
	pointed at that backend, behind a proxy in this server that adds actor's session cookie, so no cookie reaches
	Bombadil's command line. It stops the scratch frontend after the run. Candidates are ungraded: replay before grading.
	"""
	if not 10 <= seconds <= 1800 or not 200 <= width <= 3840 or not 200 <= height <= 2400:
		raise Refused(RefusalCode.bad_input, "seconds must be 10 to 1800, width 200 to 3840 and height 200 to 2400")
	current = registry.require(run, *LIVE_STATES)
	data, arts = bombadil.explore(current, load_workspace(current.workspace), backend, actor, path, width, height, seconds, app)
	summary = f"{data['states']} states explored at {width}px from {path} for {seconds} s: {len(data['candidates'])} BOMB candidate(s)"
	return ToolResult(ok=True, summary=summary, data=data, artifacts=arts)
