"""Disk caps: the free space a build needs, and what a torn-down run folder may weigh. Both limits live in settings."""

import shutil

from gatekeeper_tools import registry, settings, teardown
from gatekeeper_tools.model import RefusalCode, Refused, RunState

GB = 1024**3


def free_bytes() -> int:
	path = settings.runs_root()
	while not path.exists():
		path = path.parent
	return shutil.disk_usage(path).free


def require_room(what: str) -> None:
	"""Refuse disk_cap before a build when the disk under the run folders is low."""
	free, need = free_bytes(), settings.min_free_bytes()
	if free < need:
		raise Refused(RefusalCode.disk_cap, f"{what} needs {need / GB:.1f} GB free under {settings.runs_root()}, and {free / GB:.1f} GB is free. "
			"Run gc, or lower GATEKEEPER_MIN_FREE_GB.")


def report() -> dict:
	"""Disk used against the caps: free space, the home and run folders, and torn-down runs over the run cap."""
	cap, runs = settings.run_cap_bytes(), []
	for run in registry.all_runs():
		if run.folder.exists():
			used = teardown.size(run.folder)
			runs.append({"run": run.id, "state": run.state, "bytes": used, "over_cap": run.state == RunState.torn_down and used > cap})
	free, need = free_bytes(), settings.min_free_bytes()
	return {
		"free_bytes": free, "min_free_bytes": need, "low": free < need, "run_cap_bytes": cap, "runs": runs,
		"over_cap": [r["run"] for r in runs if r["over_cap"]], "home_bytes": teardown.size(settings.home()),
		"tools_bytes": teardown.size(settings.tool_cache()), "runs_bytes": teardown.size(settings.runs_root()),
	}
