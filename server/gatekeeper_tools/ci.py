"""CI trust: whether a review may rely on CI for the exact head SHA instead of running the full suites again.

TRUST needs every check run on that SHA, apart from the ignored ones, completed with success, every configured trust
check among them, and at least one test job. Whatever the verdict, the PR's own test files and every file or step CI
failed, errored or skipped must still run locally.
"""

import re

from pydantic import BaseModel

from gatekeeper_tools.config import Ci
from gatekeeper_tools.github import CheckRun, GitHub, Job, PrFile
from gatekeeper_tools.model import Refused
from gatekeeper_tools.runs import TEST_PATH

TEST_JOB = re.compile(r"\b(tests?|e2e|jest|pytest|vitest)\b", re.IGNORECASE)
SETUP_STEP = re.compile(r"\b(build|install|set ?up|database|db|cache|checkout)\b", re.IGNORECASE)
ACTIONS_RUN = re.compile(r"/actions/runs/(\d+)")
STAMP = re.compile(r"^\S+Z ")
ANSI = re.compile(r"\x1b\[[0-9;]*m")
FAILED = [re.compile(r"^(?:FAILED|ERROR) (\S+?\.py)"), re.compile(r"^FAIL (\S+\.(?:test|spec)\.[cm]?[jt]sx?)")]
SKIPPED = re.compile(r"^SKIPPED \[\d+\] (\S+?\.py)")
ALWAYS = "the run's own scratch and stress tests"


class Trust(BaseModel):
	sha: str
	trust: bool
	reasons: list[str]
	checks: list[dict]
	relied_on: dict[str, list[str]]
	must_run: dict[str, list[str]]


def log_files(text: str) -> tuple[set[str], set[str]]:
	"""Test files a job log reports as failed or errored, and as skipped (pytest -ra summary, Jest FAIL lines)."""
	failed, skipped = set(), set()
	for raw in text.splitlines():
		line = ANSI.sub("", STAMP.sub("", raw))
		for pattern in FAILED:
			if m := pattern.match(line):
				failed.add(m.group(1))
		if m := SKIPPED.match(line):
			skipped.add(m.group(1))
	return failed, skipped


def verdict(ci: Ci, sha: str, checks: list[CheckRun], jobs: dict[int, Job], logs: dict[int, str | None], changed_tests: list[str]) -> Trust:
	"""A pure function of what GitHub reported. `jobs` and `logs` hold the test checks' Actions jobs; a None log was unreadable."""
	considered = [c for c in checks if c.name not in ci.ignore]
	reasons: list[str] = []
	relied: dict[str, list[str]] = {}
	for c in considered:
		if c.head_sha != sha:
			reasons.append(f"{c.name}: ran on {c.head_sha[:12]}, not the head")
		elif c.status != "completed":
			reasons.append(f"{c.name}: status {c.status}")
		elif c.conclusion != "success":
			reasons.append(f"{c.name}: conclusion {c.conclusion}")
		else:
			m = ACTIONS_RUN.search(c.details_url or "")
			relied.setdefault(m.group(1) if m else f"check-{c.id}", []).append(c.name)
	names = {c.name for c in considered}
	reasons += [f"{name}: no check run on this SHA" for name in ci.trust_checks if name not in names]
	if not considered:
		reasons.append("no check runs on this SHA")
	elif not any(TEST_JOB.search(c.name) for c in considered):
		reasons.append("no test job among the check runs, so there is nothing to trust")
	failed, skipped, skipped_steps = set(), set(), []
	for c in considered:
		if not TEST_JOB.search(c.name) or c.id not in logs:
			continue
		if logs[c.id] is None:
			reasons.append(f"{c.name}: job log unreadable, so the files CI skipped are unknown")
		else:
			f, s = log_files(logs[c.id])
			failed |= f
			skipped |= s
		job = jobs.get(c.id)
		for step in job.steps if job else []:
			if step.conclusion == "skipped" and TEST_JOB.search(step.name) and not SETUP_STEP.search(step.name):
				skipped_steps.append(f"{c.name} / {step.name}")
	return Trust(
		sha=sha,
		trust=not reasons,
		reasons=reasons,
		checks=[{"name": c.name, "status": c.status, "conclusion": c.conclusion, "head_sha": c.head_sha} for c in considered],
		relied_on=relied if not reasons else {},
		must_run={
			"changed_tests": changed_tests,
			"ci_failed": sorted(failed),
			"ci_skipped": sorted(skipped),
			"skipped_steps": skipped_steps,
			"always": [ALWAYS],
		},
	)


def assess(gh: GitHub, repo: str, ci: Ci, sha: str, files: list[PrFile]) -> Trust:
	"""Read the head's check runs, and the job and log of each GitHub Actions test check, then judge them."""
	checks = gh.check_runs(repo, sha)
	jobs: dict[int, Job] = {}
	logs: dict[int, str | None] = {}
	for c in checks:
		if c.name in ci.ignore or not TEST_JOB.search(c.name) or c.head_sha != sha or not ACTIONS_RUN.search(c.details_url or ""):
			continue
		try:
			jobs[c.id] = gh.job(repo, c.id)
			logs[c.id] = gh.job_log(repo, c.id)
		except Refused:
			logs[c.id] = None
	changed = [f.path for f in files if f.status != "removed" and TEST_PATH.search(f.path)]
	return verdict(ci, sha, checks, jobs, logs, changed)
