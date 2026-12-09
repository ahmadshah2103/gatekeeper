"""Machine-wide locations and limits. P1-2 adds ~/.config/gatekeeper/machine.yml on top of these defaults."""

import os
from pathlib import Path


def home() -> Path:
	"""Shared machine state: registry, locks, tool cache."""
	return Path(os.environ.get("GATEKEEPER_HOME", Path.home() / ".cache" / "gatekeeper"))


def runs_root() -> Path:
	"""Run folders, kept apart from caches so proofs survive cache cleanup."""
	return Path(os.environ.get("GATEKEEPER_RUNS", Path.home() / "gatekeeper-runs"))


def max_active_runs() -> int:
	return int(os.environ.get("GATEKEEPER_MAX_RUNS", "1"))


def config_dir() -> Path:
	"""Per-person files: workspace machine files and external profiles. Never committed."""
	return Path(os.environ.get("GATEKEEPER_CONFIG", Path.home() / ".config" / "gatekeeper"))


def git_remote(slug: str) -> str:
	"""Where mirrors fetch from. Tests point it at local repos with GATEKEEPER_GIT_REMOTE, e.g. /tmp/remotes/{slug}."""
	return os.environ.get("GATEKEEPER_GIT_REMOTE", "https://github.com/{slug}.git").format(slug=slug)


def heavy_slots() -> int:
	"""Installs and builds that may run at once on this machine, across every session."""
	return int(os.environ.get("GATEKEEPER_HEAVY_SLOTS", "2"))


def run_cap_bytes() -> int:
	"""What a torn-down run folder may weigh: proofs, logs and the ledger."""
	return int(float(os.environ.get("GATEKEEPER_RUN_CAP_GB", "2")) * 1024**3)


def min_free_bytes() -> int:
	"""Free disk a build needs before it starts."""
	return int(float(os.environ.get("GATEKEEPER_MIN_FREE_GB", "5")) * 1024**3)


def tool_cache() -> Path:
	"""Pinned outside tools. Apart from home, so a container image can carry its tools while home is a mounted volume."""
	return Path(os.environ.get("GATEKEEPER_TOOL_CACHE", home() / "tools"))


def ci() -> bool:
	"""CI mode: runs draft but never post, and each run's briefing and drafts go to `ci_out()` as an artifact."""
	return os.environ.get("GATEKEEPER_CI", "").lower() not in ("", "0", "false", "no")


def ci_out() -> Path:
	return Path(os.environ.get("GATEKEEPER_CI_OUT", runs_root() / "ci"))
