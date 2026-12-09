"""Tools that reach a run's own servers: requests as a seeded actor, and proof scripts."""

from gatekeeper_tools import fence, registry
from gatekeeper_tools.app import mcp, refusing
from gatekeeper_tools.config import load_workspace
from gatekeeper_tools.model import RunState, ToolResult

REACH_STATES = (RunState.built, RunState.healthy, RunState.helpers)


@mcp.tool()
@refusing
def http_as(run: str, actor: str, method: str, path: str, target: str | None = None, body_file: str | None = None,
	headers: dict[str, str] | None = None) -> ToolResult:
	"""Send one request to a run's own server as a seeded actor, and write the full response, redacted, to a file.

	target is `<repo short>[.<app>]` for a head-side server or `scratch:<tag>`; it defaults to the run's first backend. The URL
	is always 127.0.0.1 at the server's recorded port, so path must start with one / and hold no host. actor is a role from
	the app's actors, or `anon`. Sessions are cached and renewed once on a 401. body_file must be a file inside the run folder.
	Redirects are returned, never followed. Set-Cookie and other secret values are hidden in what comes back.
	"""
	current = registry.require(run, *REACH_STATES)
	data, art = fence.request(current, load_workspace(current.workspace), actor, method, path, target, body_file, headers or {})
	summary = f"{method.upper()} {path} as {actor} on {data['target']}: {data['status']}{' after a fresh login' if data['relogged'] else ''}"
	return ToolResult(ok=True, summary=summary, data=data, artifacts=[art])


@mcp.tool()
@refusing
def run_script(run: str, area: str, script: str, actor: str | None = None, timeout: int = 300) -> ToolResult:
	"""Run a proof script from the run's `proofs/<area>/` folder and write its output, redacted, to a file.

	`.py` runs with `python3 -I` and `.sh` with `sh`, in the proof folder, with a minimal env plus GK_URLS (JSON of the run's
	live server URLs by target name). With an actor, GK_AUTH holds one header line for the first backend, such as
	`Cookie: sid=...`; pass it to curl on stdin (`printf '%s\\n' "$GK_AUTH" | curl -H @- ...`), never as an argument.

	This is a fence, not a sandbox. The script refuses when its text names an http(s) URL outside 127.0.0.1 and the run's
	ports, and proxy variables point at a dead local port, but a script that builds a URL at run time or opens a raw socket
	is not stopped. Keep exploit scripts aimed at GK_URLS.
	"""
	current = registry.require(run, *REACH_STATES)
	data, art = fence.script(current, load_workspace(current.workspace), area, script, actor, timeout)
	ran = "timed out" if data["timed_out"] else f"exited {data['exit']}"
	return ToolResult(ok=True, summary=f"{data['script']} {ran}", data=data, artifacts=[art])
