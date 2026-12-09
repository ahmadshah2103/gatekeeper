"""Picking up a CI run on the person's own machine, so `post_review` can post its drafts here."""

from pathlib import Path

from gatekeeper_tools import cimode
from gatekeeper_tools.app import mcp, refusing
from gatekeeper_tools.model import ToolResult


@mcp.tool()
@refusing
def ci_import(path: str) -> ToolResult:
	"""Import a CI run's artifact folder (downloaded with `gh run download`) as a drafted run on this machine.
	Then call `post_review` with the returned run for each PR: it re-checks the head and asks the person to approve.
	Importing the same artifact again returns the same run."""
	run, new = cimode.import_run(Path(path).expanduser())
	manifest = cimode.Manifest.model_validate_json((run.folder / cimode.MANIFEST).read_text())
	briefing = run.folder / cimode.BRIEFING
	return ToolResult(
		ok=True,
		summary=f"{'imported' if new else 'already imported'} CI run {manifest.run} as {run.id} ({run.state})",
		data={
			"run": run.id,
			"state": run.state,
			"ci_run": manifest.run,
			"actions": manifest.actions.model_dump(),
			"briefing": str(briefing) if briefing.is_file() else None,
			"drafts": {key: {**d.model_dump(), "file": str(run.folder / d.file)} for key, d in manifest.drafts.items()},
		},
	)
