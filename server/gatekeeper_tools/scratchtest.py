"""Scratch tests: a helper's test file from the run's proofs folder, run inside the head checkout so it sees the repo's own
fixtures, then taken out again.

The test is copied into the head worktree under a `gkscratch_` name, in the folder it mirrors under
`proofs/<area>/scratch/` or the folder the caller names. It runs with the app's own runner (pytest from the app's .venv, or
vitest or jest from its node_modules) and the app's env. When the app has a database, the test gets a fresh clone of the
seeded one, never the shared DB. Afterwards the copy, and every other untracked file the run left in the worktree, is
removed. Copies happen under a per-worktree lock that run_tests also takes, so a full suite never sees one, and taking the
lock removes a copy that a crashed call left behind.
"""

import fcntl
import os
import subprocess
from contextlib import ExitStack, contextmanager
from pathlib import Path

from gatekeeper_tools import artifacts, build, fence, procenv, runners, secrets, services, testruns, worktrees
from gatekeeper_tools import db as dbops
from gatekeeper_tools.config import Workspace
from gatekeeper_tools.model import Artifact, RefusalCode, Refused, Run

PREFIX = "gkscratch_"
DB_SUFFIX = "scratchtest"
JS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"}


def _state(run: Run, tree: Path, what: str) -> Path:
	return run.folder / "state" / f"{tree.name}.{what}"


@contextmanager
def held(run: Run, tree: Path, what: str):
	"""The worktree's lock, refusing busy while another call holds it. Taking it removes a copy a crashed call left."""
	lock = _state(run, tree, "lock")
	lock.parent.mkdir(parents=True, exist_ok=True)
	with open(lock, "a+") as fd:
		try:
			fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
		except BlockingIOError:
			fd.seek(0)
			raise Refused(RefusalCode.busy, f"{tree.name} is in use by {fd.read().strip() or 'another call'}. Call again when it ends.") from None
		fd.truncate(0)
		fd.write(f"pid {os.getpid()} {what}")
		fd.flush()
		record = _state(run, tree, "copy")
		if record.is_file():
			Path(record.read_text().strip()).unlink(missing_ok=True)
			record.unlink()
		try:
			yield
		finally:
			fd.truncate(0)


def _untracked(tree: Path) -> set[str]:
	return set(worktrees.git("ls-files", "--others", "--exclude-standard", "-z", cwd=tree).split("\0")) - {""}


def _runner(a: build.AppRef, app_dir: Path, copy: Path) -> list[str]:
	"""The app's own test runner for the copy: pytest in its .venv, or vitest or jest in its node_modules."""
	if copy.suffix == ".py":
		python = app_dir / ".venv" / "bin" / "python"
		probe = subprocess.run([str(python), "-c", "import pytest"], cwd=app_dir, capture_output=True, timeout=120, check=False) if python.exists() else None
		if probe is None or probe.returncode:
			raise Refused(RefusalCode.tool_missing, f"{a.short}.{a.name} has no .venv with pytest at the head. Its install step must make one.")
		return [str(python), "-m", "pytest", str(copy), "-p", "no:cacheprovider", "--no-header", "-rN"]
	bins = app_dir / "node_modules" / ".bin"
	if (bins / "vitest").exists():
		return [str(bins / "vitest"), "run", str(copy)]
	if (bins / "jest").exists():
		return [str(bins / "jest"), "--ci", "--runTestsByPath", str(copy)]
	raise Refused(RefusalCode.tool_missing, f"{a.short}.{a.name} has no vitest or jest in node_modules at the head")


def _folder(run: Run, test: Path, tree: Path, a: build.AppRef, place: str | None) -> Path:
	"""The worktree folder the copy goes in: place, else the folder the test mirrors under proofs/<area>/scratch/, else the app's."""
	parts = test.relative_to((run.folder / "proofs").resolve()).parts
	if place is None:
		place = str(Path(*parts[2:-1])) if len(parts) > 3 and parts[1] == "scratch" else a.cfg.dir
	folder = (tree / place).resolve()
	if not folder.is_relative_to(tree.resolve()) or not folder.is_dir():
		raise Refused(RefusalCode.bad_input, f"place {place} is not a folder of the {a.slug} head checkout")
	return folder


def execute(run: Run, ws: Workspace, a: build.AppRef, test: Path, place: str | None, timeout: float) -> tuple[dict, Artifact]:
	"""Copy the test in, run it on a DB clone, take everything it added out again, and write the log to proofs/<area>/out/."""
	if test.suffix != ".py" and test.suffix not in JS:
		raise Refused(RefusalCode.bad_input, f"a scratch test must end in .py or one of {sorted(JS)}")
	tree = runners.head_tree(run, a).resolve()
	sha = build.sha_of(run, a.slug, "head")
	if worktrees.git("rev-parse", "HEAD", cwd=tree) != sha:
		raise Refused(RefusalCode.head_moved, f"the {a.slug} worktree is not at the run's head {sha[:12]}. Call build_move first.")
	app_dir = tree / a.cfg.dir
	copy = _folder(run, test, tree, a, place) / f"{PREFIX}{test.name}"
	area = test.relative_to((run.folder / "proofs").resolve()).parts[0]
	log = fence.numbered(run.folder / "proofs" / area / "out", lambda n: f"{test.stem}-{n}.log")
	ctx = procenv.static_ctx(a.profile, tree, a.name)
	with ExitStack() as stack:
		stack.enter_context(held(run, tree, f"scratch test {test.name}"))
		stack.enter_context(build.heavy(f"{run.id} scratch test {test.name}"))
		db_env = {}
		if a.cfg.db:
			pg = dbops.Pg(run, services.ensure(run, ws, a.slug, a.name)[a.cfg.db.service])
			db = run.db(DB_SUFFIX)
			dbops.clone(pg, build.template(run, build.DB_SUFFIX["head"]), db, force=True)
			stack.callback(dbops.drop, pg, db)
			db_ctx, db_env = dbops.connection(pg, db)
			ctx |= db_ctx
		if copy.exists():
			raise Refused(RefusalCode.bad_input, f"{copy.relative_to(tree)} already exists in the worktree")
		cmd = _runner(a, app_dir, copy)
		env = procenv.build(ws, a.profile, a.name, ctx, strict=False) | db_env | fence.NO_EGRESS | {"CI": "true", "PYTHONDONTWRITEBYTECODE": "1"}
		before = _untracked(tree)
		record = _state(run, tree, "copy")
		record.write_text(str(copy))
		try:
			copy.write_bytes(test.read_bytes())
			ran = runners.run(cmd, app_dir, env, log, timeout)
		finally:
			left = sorted(_untracked(tree) - before)
			for rel in left:
				(tree / rel).unlink(missing_ok=True)
			copy.unlink(missing_ok=True)
			record.unlink(missing_ok=True)
	status = "timed out" if ran.stopped else "passed" if ran.code == 0 else "failed"
	text = log.read_text(errors="replace")
	head = f"$ {' '.join(cmd)}\n# {a.slug} at {sha}, run as {copy.relative_to(tree)}\n# {status}, exit {ran.code}\n"
	art = artifacts.write(log, head + text, secrets.known(run, ws))
	if ran.stopped:
		raise Refused(RefusalCode.command_failed, f"{test.name} ran past {timeout:.0f} s and was stopped. Log: {art.path}")
	return {
		"status": status,
		"exit": ran.code,
		"counts": testruns.log_counts(text),
		"test": runners.rel(run, test),
		"ran_as": str(copy.relative_to(tree)),
		"proof": runners.rel(run, log),
		"proven_at": {a.slug: sha},
		"removed": [rel for rel in left if tree / rel != copy],
		"seconds": round(ran.seconds, 1),
	}, art
