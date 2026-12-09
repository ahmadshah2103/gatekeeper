"""Running a repo's tests the way CI does, and the run's test ledger in `<run folder>/tests.sqlite`.

A suite runs from a clean env: a few base keys, TZ=UTC, CI=true, and the env the workflow gives each step. Nothing
from the person's env files reaches it. One ledger row stands for one suite, SHA and selection. Asking again returns
that row instead of running the suite twice, unless the caller gives a reason for a deliberate rerun.
"""

import json
import os
import re
import shlex
import signal
import sqlite3
import subprocess
import time
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from gatekeeper_tools import procenv, procs, secrets
from gatekeeper_tools.model import RefusalCode, Refused, Run
from gatekeeper_tools.workflows import Suite

SCHEMA = """
CREATE TABLE IF NOT EXISTS test_runs (
	n INTEGER PRIMARY KEY,
	key TEXT NOT NULL,
	entry TEXT NOT NULL,
	runner TEXT NOT NULL
)
"""
ANSI = re.compile(r"\x1b\[[0-9;]*m")
SUMMARY = re.compile(r"^(=+ .* in [\d.]+s.*=+|\s*Tests:?\s+.*)$")
COUNT = re.compile(r"(\d+) (passed|failed|errors?|skipped)\b")
PG_URL = re.compile(r"^postgres(?:ql)?(?:\+\w+)?://")
REDIS_URL = re.compile(r"^rediss?://")
PG_KEYS = ("PGHOST", "PGPORT", "PGUSER", "PGPASSWORD", "PGDATABASE")


class Entry(BaseModel):
	"""One ledger row. `state` is running, done or abandoned (its runner died before it finished)."""

	n: int
	repo: str
	sha: str
	suite: str
	selection: list[str]
	reason: str | None
	state: str
	started_at: str
	ended_at: str | None = None
	exit_code: int | None = None
	failed_step: str | None = None
	counts: dict[str, int] | None = None
	log: str
	junit: list[str] = []
	env_keys: list[str] = []


@contextmanager
def connect(run: Run, write: bool = False):
	conn = sqlite3.connect(run.folder / "tests.sqlite", timeout=30, isolation_level=None)
	conn.row_factory = sqlite3.Row
	try:
		conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
		conn.execute(SCHEMA)
		yield conn
		conn.execute("COMMIT")
	except BaseException:
		if conn.in_transaction:
			conn.execute("ROLLBACK")
		raise
	finally:
		conn.close()


def _me() -> str:
	return f"{os.getpid()} {procs.lstart(os.getpid())}"


def _alive(runner: str) -> bool:
	pid, start = runner.split(" ", 1)
	return procs.lstart(int(pid)) == start


def key(repo: str, sha: str, suite: str, selection: list[str]) -> str:
	return json.dumps([repo, sha, suite, selection])


def claim(run: Run, repo: str, sha: str, suite: str, selection: list[str], reason: str | None) -> tuple[Entry, bool]:
	"""The finished entry for these inputs and True, or a new running entry and False. Refuses while another runs them."""
	k = key(repo, sha, suite, selection)
	with connect(run, write=True) as conn:
		row = conn.execute("SELECT * FROM test_runs WHERE key = ? ORDER BY n DESC LIMIT 1", (k,)).fetchone()
		if row:
			last = Entry.model_validate_json(row["entry"])
			if last.state == "running" and _alive(row["runner"]):
				raise Refused(RefusalCode.busy, f"{suite} on {sha[:12]} is running now as entry {last.n}, since {last.started_at}")
			if last.state == "running":
				_save(conn, last.model_copy(update={"state": "abandoned"}))
			elif last.state == "done" and not reason:
				return last, True
		n = conn.execute("SELECT COALESCE(MAX(n), 0) + 1 FROM test_runs").fetchone()[0]
		log = run.folder / "tests" / str(n) / "run.log"
		entry = Entry(
			n=n, repo=repo, sha=sha, suite=suite, selection=selection, reason=reason, state="running",
			started_at=datetime.now(UTC).isoformat(timespec="seconds"), log=str(log),
		)
		conn.execute("INSERT INTO test_runs VALUES (?, ?, ?, ?)", (n, k, entry.model_dump_json(), _me()))
	return entry, False


def _save(conn: sqlite3.Connection, entry: Entry) -> None:
	conn.execute("UPDATE test_runs SET entry = ? WHERE n = ?", (entry.model_dump_json(), entry.n))


def finish(run: Run, entry: Entry) -> Entry:
	with connect(run, write=True) as conn:
		_save(conn, entry)
	return entry


def check_ready(tree: Path, suite: Suite, selection: list[str]) -> None:
	"""Refuse a run CI would not make: a .env in the checkout, an unresolved expression, a selection with no single target."""
	for cwd in {".", *(s.cwd for s in suite.steps)}:
		dotenv = tree / cwd / ".env"
		if dotenv.exists():
			raise Refused(RefusalCode.dotenv_present, f"{dotenv} exists. CI's checkout has none, and settings may read it. Move it out of the worktree.")
	if suite.unresolved:
		raise Refused(RefusalCode.unsupported, f"{suite.id} needs expressions this tool cannot resolve: {'; '.join(suite.unresolved)}")
	tests = [s for s in suite.steps if s.kind == "test"]
	if selection and (len(tests) != 1 or "\n" in tests[0].run):
		raise Refused(RefusalCode.bad_input, f"{suite.id} has {len(tests)} test step(s); a selection needs exactly one single-line test command")


def service_needs(suite: Suite) -> set[str]:
	values = [(k, v) for s in suite.steps for k, v in s.env.items()]
	needs = {"postgres" for k, v in values if PG_URL.match(v) or k in PG_KEYS}
	return needs | {"redis" for _, v in values if REDIS_URL.match(v)}


def rewrite(env: dict[str, str], pg: dict[str, str] | None, redis_port: int | None) -> dict[str, str]:
	"""Point CI's service URLs and PG* keys at the run's own containers. An admin URL keeps its admin database."""
	out = dict(env)
	for k, v in env.items():
		if pg and PG_URL.match(v):
			scheme, rest = v.split("://", 1)
			path, _, query = rest.partition("/")[2].partition("?")
			db = path if path in ("postgres", "template1") else pg["PGDATABASE"]
			out[k] = f"{scheme}://{pg['PGUSER']}:{pg['PGPASSWORD']}@127.0.0.1:{pg['PGPORT']}/{db}" + (f"?{query}" if query else "")
		elif redis_port and REDIS_URL.match(v):
			scheme, rest = v.split("://", 1)
			out[k] = f"{scheme}://127.0.0.1:{redis_port}/{rest.partition('/')[2]}"
	if pg:
		out |= {k: pg[k] for k in PG_KEYS if k in env}
	return out


def _env(step_env: dict[str, str], services: tuple[dict[str, str] | None, int | None], junit: Path | None) -> dict[str, str]:
	env = {k: os.environ[k] for k in procenv.BASE_KEYS if k in os.environ}
	env |= {"CI": "true", "TZ": "UTC"} | rewrite(step_env, *services)
	if junit:
		env["PYTEST_ADDOPTS"] = f"{env.get('PYTEST_ADDOPTS', '')} --junitxml={junit} -o junit_family=xunit2".strip()
	return env


def _run(command: str, cwd: Path, env: dict[str, str], log: Path, seconds: float) -> int:
	with log.open("ab") as out:
		proc = subprocess.Popen(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", command], cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
		try:
			return proc.wait(timeout=max(seconds, 1))
		except subprocess.TimeoutExpired:
			os.killpg(proc.pid, signal.SIGKILL)
			proc.wait()
			out.write(f"\n== killed after the {seconds:.0f} s left of the timeout\n".encode())
			return 124


def execute(entry: Entry, tree: Path, suite: Suite, services: tuple[dict[str, str] | None, int | None], hide: list[str], timeout: float) -> Entry:
	"""Run the suite's setup and test steps in order, stopping at the first that fails, as CI does."""
	log = Path(entry.log)
	log.parent.mkdir(parents=True, exist_ok=True)
	log.write_text(f"== {suite.id} at {entry.sha}\n")
	deadline = time.monotonic() + timeout
	code, failed, junits, keys = 0, None, [], set()
	for i, step in enumerate(suite.steps):
		cwd = (tree / step.cwd).resolve()
		if not cwd.is_relative_to(tree.resolve()) or not cwd.is_dir():
			raise Refused(RefusalCode.bad_config, f"{suite.id} step {step.name}: working directory {step.cwd} is not in the checkout")
		command = step.run + (" " + shlex.join(entry.selection) if step.kind == "test" and entry.selection else "")
		junit = log.parent / f"junit-{i}.xml" if step.kind == "test" else None
		env = _env(step.env, services, junit)
		keys |= set(env)
		with log.open("a") as out:
			out.write(f"\n== {step.kind}: {step.name} (cwd {step.cwd})\n$ {command}\n")
		code = _run(command, cwd, env, log, deadline - time.monotonic())
		if junit and junit.is_file():
			junits.append(junit)
		if code != 0:
			failed = step.name
			break
	secrets.redact_file(log, hide)
	return entry.model_copy(
		update={
			"state": "done", "ended_at": datetime.now(UTC).isoformat(timespec="seconds"), "exit_code": code, "failed_step": failed,
			"counts": junit_counts(junits) or log_counts(log.read_text(errors="replace")), "junit": [str(j) for j in junits],
			"env_keys": sorted(keys),
		}
	)


def junit_counts(paths: list[Path]) -> dict[str, int] | None:
	totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
	for path in paths:
		root = ET.parse(path).getroot()
		for suite in [root] if root.tag == "testsuite" else root.iter("testsuite"):
			for name in totals:
				totals[name] += int(suite.get(name) or 0)
	if not paths:
		return None
	passed = totals["tests"] - totals["failures"] - totals["errors"] - totals["skipped"]
	return {"passed": passed, "failed": totals["failures"], "errors": totals["errors"], "skipped": totals["skipped"]}


def log_counts(text: str) -> dict[str, int] | None:
	"""Counts from pytest's last line, or Jest's and Vitest's Tests line, when no junit file was written."""
	counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
	found = False
	for raw in text.splitlines():
		line = ANSI.sub("", raw)
		if SUMMARY.match(line):
			for n, word in COUNT.findall(line):
				counts["errors" if word.startswith("error") else word] += int(n)
				found = True
	return counts if found else None
