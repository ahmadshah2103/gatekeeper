"""Hypothesis claim-property tests, run with pytest in the app's own venv at the head checkout, never in the server's.

The test is a helper-written file in the run's proofs folder. The head app directory and the test's folder go on
PYTHONPATH, so the test imports the PR's code. With `db`, the test gets its own clone of the head's seeded DB.
"""

import json
import os
import re
import subprocess
from contextlib import ExitStack
from pathlib import Path

from gatekeeper_tools import artifacts, build, fence, procenv, runners, secrets, services
from gatekeeper_tools import db as dbops
from gatekeeper_tools.config import Workspace
from gatekeeper_tools.model import RefusalCode, Refused, Run

FALSIFYING = r"(?:Falsifying (?:explicit )?example|Failing test case): "
DB_SUFFIX = "hyp"


def venv_python(a: build.AppRef, app_dir: Path) -> Path:
	python = app_dir / ".venv" / "bin" / "python"
	if not python.exists():
		raise Refused(RefusalCode.not_found, f"{a.short}.{a.name} has no .venv at the head. Hypothesis runs in the app's own venv, so its install step must make one.")
	probe = subprocess.run([str(python), "-c", "import hypothesis, pytest"], cwd=app_dir, capture_output=True, timeout=120, check=False)
	if probe.returncode != 0:
		raise Refused(RefusalCode.tool_missing, f"hypothesis or pytest is not installed in {a.short}.{a.name}'s venv. Add both to the app's test "
			"dependencies (for example `uv add --dev hypothesis pytest`) and build again.")
	return python


def parse(log: str, code: int | None) -> dict:
	"""What the pytest log says: held, falsified with Hypothesis's shrunk example, or neither."""
	found = re.search(FALSIFYING + r"(.*?\n(?:E\s+)?\))", log, re.DOTALL) or re.search(FALSIFYING + r"(.*)", log)
	assertion = re.findall(r"^E\s+(AssertionError.*|assert .*)$", log, re.MULTILINE)
	failed = re.search(r"(\d+) failed", log)
	status = "held" if code == 0 else "falsified" if code == 1 and (found or failed) else "error"
	return {
		"status": status,
		"exit": code,
		"falsifying": re.sub(r"\n(E\s+)?", " ", found.group(1)).strip() if found else None,
		"assertion": assertion[0][:600] if assertion else None,
		"examples": re.findall(r"- (\d+) passing(?: examples)?, (\d+) failing", log)[:2],
	}


def execute(run: Run, ws: Workspace, a: build.AppRef, test: Path, use_db: bool, extra: dict[str, str], timeout: float) -> tuple[dict, list, Path]:
	if use_db and not a.cfg.db:
		raise Refused(RefusalCode.not_configured, f"{a.short}.{a.name} has no db to clone; run without db")
	tree = runners.head_tree(run, a)
	app_dir = tree / a.cfg.dir
	python = venv_python(a, app_dir)
	out = runners.folder(run, "hypothesis", test.stem)
	ctx = procenv.static_ctx(a.profile, tree, a.name)
	with ExitStack() as stack:
		db_env = {}
		if use_db:
			stack.enter_context(build.heavy(f"{run.id} hypothesis {test.name}"))
			pg = dbops.Pg(run, services.ensure(run, ws, a.slug, a.name)[a.cfg.db.service])
			target = run.db(DB_SUFFIX)
			dbops.clone(pg, build.template(run, build.DB_SUFFIX["head"]), target, force=True)
			stack.callback(dbops.drop, pg, target)
			db_ctx, db_env = dbops.connection(pg, target)
			ctx |= db_ctx
		env = procenv.build(ws, a.profile, a.name, ctx, strict=False) | db_env | fence.NO_EGRESS | extra
		env |= {"PYTHONPATH": os.pathsep.join([str(app_dir), str(test.parent)]), "PYTHONDONTWRITEBYTECODE": "1"}
		cmd = [str(python), "-m", "pytest", str(test), "-p", "no:cacheprovider", "-q", "-x", "--no-header", "-rN",
			"--hypothesis-show-statistics", "-o", "addopts=", "--rootdir", str(test.parent)]
		ran = runners.run(cmd, test.parent, env, out / "pytest.log", timeout)
	hide = secrets.known(run, ws)
	log = artifacts.write(out / "pytest.log", (out / "pytest.log").read_text(errors="replace"), hide)
	if ran.stopped:
		raise Refused(RefusalCode.command_failed, f"{test.name} ran past {timeout:.0f} s and was stopped. Log: {log.path}")
	result = parse(Path(log.path).read_text(), ran.code) | {"test": runners.rel(run, test), "db": use_db, "env": sorted(extra), "seconds": round(ran.seconds, 1)}
	if result["status"] == "error":
		raise Refused(RefusalCode.command_failed, f"pytest exited {ran.code} on {test.name} without a held or falsified result. Log: {log.path}")
	summary = artifacts.write(out / "result.json", json.dumps(result, indent=1), hide)
	return result, [summary, log], out


def candidate(run: Run, a: build.AppRef, test: Path, result: dict, proofs: list) -> dict:
	key = runners.rel(run, test)
	example = result["falsifying"] or f"an explicit example row failed: {result['assertion'] or 'see the log'}"
	return runners.candidate(
		id=runners.ids(run, "HYP", [key])[key],
		title=f"claim violated under generated sequences ({test.stem})",
		check=["HYP-CLAIM"],
		owning_area="code",
		repo=a.slug,
		location={"path": key, "on_diff": False},
		severity={"code": "P2"},
		trigger=f"Hypothesis's shrunk falsifying example: {example[:1500]}",
		failure=result["assertion"] or "the property failed; see the log",
		fix="Make the code keep the claim for the shrunk example, then keep the example as a regression test.",
		missing_test={"where": "the repo's tests, next to the code the property drives", "input": example[:500], "assert": "the claim the property checks"},
		verification="tested",
		proven_at={a.slug: build.sha_of(run, a.slug, "head")},
		proof=[{"path": runners.rel(run, Path(art.path))} for art in proofs],
	)
