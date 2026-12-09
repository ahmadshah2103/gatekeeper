"""Tools that create runs and read PR heads."""

from pydantic import BaseModel, Field

from gatekeeper_tools import __version__, github, registry, runs
from gatekeeper_tools.app import mcp, refusing
from gatekeeper_tools.config import load_workspace
from gatekeeper_tools.model import PrRef, ToolResult


@mcp.tool()
def ping() -> str:
	"""Return the tool server's name and version."""
	return f"gatekeeper-tools {__version__}"


class PrInput(BaseModel):
	repo: str = Field(description="owner/name")
	number: int


@mcp.tool()
@refusing
def run_create(workspace: str, prs: list[PrInput]) -> ToolResult:
	"""Start a review run for one or more PRs. Records head and base SHAs as checkpoint 1."""
	refs = [PrRef(repo=p.repo, number=p.number) for p in prs]
	run = runs.create(github.default(), load_workspace(workspace), refs)
	return ToolResult(
		ok=True,
		summary=f"run {run.id} created",
		data={
			"run": run.id,
			"folder": str(run.folder),
			"db_prefix": run.db_prefix,
			"ports": [run.ports.start, run.ports.stop - 1],
			"prs": [p.model_dump() for p in run.prs],
		},
	)


@mcp.tool()
@refusing
def head_check(run: str) -> ToolResult:
	"""Re-read every PR's head and base and classify how far the head moved since the run started."""
	current = registry.get(run)
	_, per_pr, worst, n = runs.head_check(github.default(), current)
	return ToolResult(ok=True, summary=f"checkpoint {n}: {worst}", data={"checkpoint": n, "delta": worst, "prs": per_pr})


@mcp.tool()
@refusing
def run_status(run: str) -> ToolResult:
	"""Show a run's state, ports, DB prefix, and PR heads."""
	current = registry.get(run)
	return ToolResult(ok=True, summary=f"run {current.id} is {current.state}", data=current.model_dump(mode="json"))


@mcp.tool()
@refusing
def workspace_show(workspace: str) -> ToolResult:
	"""Load a workspace's config and list each repo's apps and every field not yet confirmed.

	Each repo also carries its full `config` and its `profile_dir`, the folder that holds the sensitive-file list,
	ownership, UX rules, pitfalls and Semgrep rules. Skills read their `{profile.*}` facts from these two."""
	ws = load_workspace(workspace)
	repos = {}
	for slug, profile in ws.repos.items():
		unconfirmed = sorted(path for path, entry in profile.lock.fields.items() if entry.status not in ("confirmed", "default"))
		repos[slug] = {
			"name": profile.config.name,
			"apps": {name: app.role for name, app in profile.config.apps.items()},
			"unconfirmed": unconfirmed,
			"profile_dir": str(profile.profile_dir),
			"config": profile.config.model_dump(mode="json"),
		}
	return ToolResult(ok=True, summary=f"workspace {ws.name}: {len(repos)} repo(s)", data={"repos": repos})
