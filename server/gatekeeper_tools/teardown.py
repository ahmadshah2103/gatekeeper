"""Ending a run, and cleaning up after runs that ended badly. Every step checks its own result, and running it again converges."""

import os
import shutil
import subprocess
import time
from pathlib import Path

from gatekeeper_tools import procs, registry, secrets, services, settings
from gatekeeper_tools.config import load_workspace
from gatekeeper_tools.model import ACTIVE, Refused, Run, RunState

DROPPED = ("src", "dumps", "state")


def ancestor_groups() -> set[int]:
	"""Process groups of this process and every ancestor. Signalling one of them would kill the session doing the review."""
	groups, pid = set(), os.getpid()
	while pid > 1:
		try:
			groups.add(os.getpgid(pid))
		except ProcessLookupError:
			break
		out = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True, check=False).stdout.strip()
		pid = int(out) if out.isdigit() else 0
	return groups


def hidden(run: Run) -> list[str]:
	"""Values to redact from the run's logs. Teardown must work even when the workspace config is gone, so it falls back to the run's own secret files."""
	try:
		return secrets.known(run, load_workspace(run.workspace))
	except Refused:
		root = run.folder / "secrets"
		return [p.read_text().strip() for p in root.glob("*") if p.is_file()] if root.exists() else []


def size(path: Path) -> int:
	if not path.exists():
		return 0
	out = subprocess.run(["du", "-sk", str(path)], capture_output=True, text=True, check=False).stdout.split()
	return int(out[0]) * 1024 if out else 0


def stop_processes(run: Run) -> tuple[list[str], list[str]]:
	"""Stop every recorded process except ones sharing a group with this server or its ancestors. Returns (stopped, refused)."""
	mine, hide = ancestor_groups(), hidden(run)
	stopped, refused = [], []
	for row in registry.procs(run.id):
		if row.pgid in mine:
			refused.append(row.kind)
			registry.proc_remove(run.id, row.kind)
			continue
		procs.stop(row, hide)
		stopped.append(row.kind)
	return stopped, refused


def remove_worktrees(run: Run) -> list[str]:
	src = run.folder / "src"
	removed = []
	for mirror in sorted((settings.home() / "mirrors").glob("*.git")):
		for line in subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=mirror, capture_output=True, text=True, check=False).stdout.splitlines():
			path = Path(line.removeprefix("worktree ")) if line.startswith("worktree ") else None
			if path and path.resolve().is_relative_to(src.resolve()):
				subprocess.run(["git", "worktree", "remove", "--force", str(path)], cwd=mirror, capture_output=True, check=False)
				removed.append(path.name)
		subprocess.run(["git", "worktree", "prune"], cwd=mirror, capture_output=True, check=False)
	for name in DROPPED:
		shutil.rmtree(run.folder / name, ignore_errors=True)
	return removed


def teardown(run: Run) -> dict:
	stopped, refused = stop_processes(run)
	containers = services.down(run.id)
	trees = remove_worktrees(run)
	if run.state != RunState.torn_down:
		registry.advance(run.id, RunState.torn_down)
	left_procs = [r.kind for r in registry.procs(run.id)]
	left_containers = services.containers(run.id)
	folder, cap = size(run.folder), settings.run_cap_bytes()
	checks = {
		"no processes left": not left_procs,
		"no containers or databases left": not left_containers,
		"no worktrees left": not (run.folder / "src").exists(),
		f"run folder under {cap / 1024**3:g} GB": folder < cap,
	}
	return {
		"stopped": stopped, "not_signalled": refused, "containers": containers, "worktrees": trees,
		"folder_bytes": folder, "checks": checks, "ok": all(checks.values()),
	}


def gc(keep: int, artifact_days: int) -> dict:
	"""Cleanup across runs: dead process rows, orphaned containers, stale worktree records, old artifacts, and old run folders.

	Keeps the newest `keep` torn-down run folders, so recent proofs stay. Never touches an active run.
	"""
	runs = registry.all_runs()
	known = {r.id for r in runs}
	reaped = {r.id: procs.reap(r.id, hidden(r)) for r in runs}
	orphans = []
	for name in services.containers():
		owner = services.docker("inspect", "-f", '{{index .Config.Labels "gatekeeper.run"}}', name).stdout.decode().strip()
		state = next((r.state for r in runs if r.id == owner), None)
		if owner not in known or state not in ACTIVE:
			services.docker("rm", "-f", "-v", name)
			orphans.append(name)
	for mirror in (settings.home() / "mirrors").glob("*.git"):
		subprocess.run(["git", "worktree", "prune"], cwd=mirror, capture_output=True, check=False)
	cutoff = time.time() - artifact_days * 86400
	old = [p for p in (settings.home() / "artifacts").glob("*") if p.is_file() and p.stat().st_mtime < cutoff]
	for p in old:
		p.unlink()
	ended = sorted((r for r in runs if r.state == RunState.torn_down and r.folder.exists()), key=lambda r: r.created_at, reverse=True)
	removed = []
	for r in ended[keep:]:
		shutil.rmtree(r.folder, ignore_errors=True)
		removed.append(r.id)
	return {
		"reaped": {k: v for k, v in reaped.items() if v}, "orphan_containers": orphans, "old_artifacts": len(old),
		"run_folders_removed": removed, "home_bytes": size(settings.home()), "runs_bytes": size(settings.runs_root()),
		"mirrors": [m.name for m in (settings.home() / "mirrors").glob("*.git")],
	}
