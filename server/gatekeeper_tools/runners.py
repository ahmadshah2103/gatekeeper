"""What the check runners share: the app and checkout they run on, a capped subprocess, candidate IDs that stay the same
across reruns, and findings built in the ledger's shape.

A runner never records a finding. It returns candidates that `record_finding` accepts as they are, so the owning helper
triages each one and records it, regraded if needed.
"""

import fcntl
import json
import os
import re
import signal
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from gatekeeper_tools import artifacts, build, worktrees
from gatekeeper_tools.config import Role, Workspace
from gatekeeper_tools.findings import Finding
from gatekeeper_tools.model import Artifact, RefusalCode, Refused, Run, RunState

STATES = (RunState.built, RunState.healthy, RunState.helpers)
INLINE = 25  # candidates returned in `data`; all of them are in the candidates file
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def app_ref(ws: Workspace, run: Run, repo: str | None, app: str | None, role: Role | None = None) -> build.AppRef:
	"""The one PR app of the run that repo, app and role pick. Any may be left out when only one app fits. Companions are not
	reviewed, so they are never picked."""
	reviewed = [a for a in build.apps(ws, run) if not a.companion]
	refs = [a for a in reviewed if (repo is None or a.slug == repo) and (app is None or a.name == app) and (role is None or a.cfg.role == role)]
	if len(refs) != 1:
		known = [f"{a.slug} {a.name}" for a in reviewed]
		raise Refused(RefusalCode.bad_input, f"{len(refs)} apps of run {run.id} match repo {repo} app {app}; pass repo and app. Apps: {known}")
	return refs[0]


def head_tree(run: Run, a: build.AppRef) -> Path:
	tree = worktrees.path(run, a.short, "head")
	if not tree.is_dir():
		raise Refused(RefusalCode.bad_state, f"{a.slug} has no head checkout in run {run.id}. Call build_up first.")
	return tree


def base_tree(run: Run, a: build.AppRef) -> Path:
	"""The base side's worktree, made from the mirror if build_up has not made it yet."""
	tree, _ = worktrees.checkout(run, a.slug, a.short, "base", build.sha_of(run, a.slug, "base"))
	return tree


def added_lines(tree: Path, base: str, head: str) -> dict[str, set[int]]:
	"""New-side line numbers the diff adds or changes, per repo-relative path. Deleted files are left out."""
	lines: dict[str, set[int]] = {}
	current = None
	for row in worktrees.git("diff", "-U0", "--no-color", "--no-ext-diff", base, head, cwd=tree).splitlines():
		if row.startswith("+++ "):
			current = row[6:] if row.startswith("+++ b/") else None
			if current is not None:
				lines.setdefault(current, set())
		elif current is not None and (hunk := HUNK.match(row)):
			start, count = int(hunk.group(1)), int(hunk.group(2) or 1)
			lines[current].update(range(start, start + count))
	return lines


def folder(run: Run, tool: str, label: str) -> Path:
	"""A fresh numbered folder for one call, under `<run>/<tool>/`, so earlier calls' output stays."""
	root = run.folder / tool
	root.mkdir(parents=True, exist_ok=True)
	safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", label)[:60]
	n = sum(1 for _ in root.iterdir()) + 1
	while True:
		path = root / f"{n}-{safe}"
		try:
			path.mkdir()
			return path
		except FileExistsError:
			n += 1


@dataclass(frozen=True)
class Ran:
	code: int | None
	stopped: str | None  # "timeout", or the reason `watch` gave, when the process was killed
	seconds: float


def run(cmd: list[str], cwd: Path, env: dict[str, str], log: Path, timeout: float, watch: Callable[[], str | None] | None = None) -> Ran:
	"""Run cmd in its own process group with stdout and stderr in log. Kill the group on timeout or when watch names a reason."""
	start = time.monotonic()
	with log.open("wb") as out:
		proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
		stopped = None
		while True:
			try:
				proc.wait(timeout=0.25)
				break
			except subprocess.TimeoutExpired:
				stopped = "timeout" if time.monotonic() - start > timeout else (watch() if watch else None)
				if stopped:
					os.killpg(proc.pid, signal.SIGKILL)
					proc.wait()
					break
	return Ran(None if stopped else proc.returncode, stopped, time.monotonic() - start)


def ids(run: Run, prefix: str, keys: list[str]) -> dict[str, str]:
	"""A stable ID per key: the same check on the same thing keeps its number across calls, so recording again replaces."""
	path = run.folder / "candidates" / f"{prefix}.json"
	path.parent.mkdir(parents=True, exist_ok=True)
	with open(path.with_suffix(".lock"), "w") as lock:
		fcntl.flock(lock, fcntl.LOCK_EX)
		known = json.loads(path.read_text()) if path.is_file() else {}
		for key in keys:
			known.setdefault(key, len(known) + 1)
		path.write_text(json.dumps(known, indent=1))
	return {key: f"{prefix}-{known[key]}" for key in keys}


def candidate(**fields) -> dict:
	"""A finding in the ledger's shape, checked against the Finding schema."""
	return Finding.model_validate(fields).model_dump(mode="json", by_alias=True, exclude_none=True, exclude_defaults=True)


def rel(run: Run, path: Path) -> str:
	return str(path.resolve().relative_to(run.folder.resolve()))


def save_candidates(out: Path, found: list[dict]) -> tuple[dict, Artifact]:
	"""The candidates file, and the `data` keys that carry the candidates: up to INLINE inline, the rest by file."""
	art = artifacts.write(out / "candidates.json", json.dumps(found, indent=1), [])
	return {"candidates": found[:INLINE], "candidates_total": len(found)}, art
