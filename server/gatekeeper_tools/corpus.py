"""The corpus: past PRs with known findings, replayed through the review tools and scored (design plan §11.3).

A manifest lists cases. Each case pins its PRs at fixed base and head SHAs, names the findings a review must make
(`must_find`), the false-positive traps it must avoid (`must_not`), and the verdict each PR must get. The runner
replays every case `runs` times. Per run it creates a review run, hands it to the `reviewer` command, reads the merged
ledger and verdict the reviewer left, tears the run down, and scores it.

Pass bar, per case:
- misses tolerate model variance: each must-find, the expected verdicts, and the time limit hold in at least
  `must_find_in` of the runs;
- false alarms do not: a trap hit, or a hard-block grade without build or test proof, in any run fails the case.

The runner freezes GitHub: the reviewer sees PR state from a fixture file written from the manifest, so results do not
depend on GitHub, and a post lands in that file, never on a real PR.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from fnmatch import fnmatch
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, computed_field, model_validator

from gatekeeper_tools import findings, ledger, registry, runs, settings, teardown, worktrees
from gatekeeper_tools.config import Name, load_workspace
from gatekeeper_tools.findings import STRONG, Area, SeverityProfile
from gatekeeper_tools.github import FixtureGitHub
from gatekeeper_tools.ledger import LedgerRow
from gatekeeper_tools.model import PrRef, RefusalCode, Refused, RepoSlug, Sha
from gatekeeper_tools.verdict import CHANGES, READY

VERDICTS = {"ready": READY, "changes": CHANGES}


class Strict(BaseModel):
	model_config = ConfigDict(extra="forbid", frozen=True)


class Match(Strict):
	"""Which merged ledger rows a rule is about. Every field given must hold; a row counts only as a finding, never as a question."""

	repo: RepoSlug | None = None
	checks: list[str] = Field([], description="any of these check IDs among the row's checks")
	path: str | None = Field(None, description="glob on the row's location path")
	area: Area | None = None

	def matches(self, row: LedgerRow) -> bool:
		return (
			row.kind == "finding"
			and (self.repo is None or self.repo in row.repos)
			and (not self.checks or bool(set(self.checks) & set(row.checks)))
			and (self.path is None or fnmatch(row.location.path, self.path))
			and (self.area is None or row.owning_area == self.area)
		)


class MustFind(Match):
	name: str
	severity: str = Field(description="the row's grade on this label's axis (code or UX) is at least this severe")

	@model_validator(mode="after")
	def _narrow(self):
		if not (self.checks or self.path):
			raise ValueError(f"must_find {self.name!r} needs checks or a path, or any finding would match it")
		return self


class Trap(Match):
	"""A known false positive. A matching row graded above `max_severity` is a hit; with no `max_severity`, any matching row is."""

	name: str
	max_severity: str | None = None


class CasePr(Strict):
	repo: RepoSlug
	number: int = Field(ge=1)
	base_sha: Sha
	head_sha: Sha
	base_ref: str
	head_ref: str = "corpus"
	verdict: Literal["ready", "changes"]

	@property
	def key(self) -> str:
		return f"{self.repo}#{self.number}"


class Case(Strict):
	id: Name
	note: str | None = None
	prs: list[CasePr] = Field(min_length=1)
	must_find: list[MustFind] = []
	must_not: list[Trap] = []
	minutes: float | None = Field(None, gt=0, description="the recorded review time; runs must stay within time_factor of it")

	@model_validator(mode="after")
	def _unique(self):
		names = [m.name for m in self.must_find] + [t.name for t in self.must_not]
		if len(set(names)) != len(names):
			raise ValueError(f"case {self.id}: must_find and must_not names must be unique")
		return self


class Manifest(Strict):
	version: Literal[1]
	workspace: Name
	severity_profile: Literal["v1", "v2"] = "v2"
	git_remote: str | None = Field(None, description="where mirrors fetch from, with {slug}; default GATEKEEPER_GIT_REMOTE or GitHub")
	reviewer: list[str] = Field(min_length=1, description="argv of the review; {run} and {workspace} are filled in")
	runs: int = Field(3, ge=1)
	must_find_in: int = Field(2, ge=1, description="runs in which each must-find, the verdicts and the time limit must hold")
	time_factor: float = Field(1.5, gt=1)
	cases: list[Case] = Field(min_length=1)

	@model_validator(mode="after")
	def _consistent(self):
		if self.must_find_in > self.runs:
			raise ValueError(f"must_find_in {self.must_find_in} is more than runs {self.runs}")
		ids = [c.id for c in self.cases]
		if len(set(ids)) != len(ids):
			raise ValueError("case ids must be unique")
		labels = set(findings.load_profile(self.severity_profile).rank)
		for case in self.cases:
			given = [m.severity for m in case.must_find] + [t.max_severity for t in case.must_not if t.max_severity]
			if unknown := sorted(set(given) - labels):
				raise ValueError(f"case {case.id}: {unknown} are not labels of profile {self.severity_profile}")
		return self


def load(path: Path) -> Manifest:
	try:
		return Manifest.model_validate(yaml.safe_load(path.read_text()))
	except (yaml.YAMLError, ValidationError) as exc:
		raise Refused(RefusalCode.bad_input, f"{path}: {exc}") from exc


# Scoring: pure functions of what was expected and what a run recorded.


class RunScore(BaseModel):
	run: str
	minutes: float
	error: str | None = None
	found: dict[str, str] = Field({}, description="must-find name to the ID of the row that met it")
	missed: list[str] = []
	traps: dict[str, list[str]] = Field({}, description="trap name to the IDs of the rows that hit it")
	unproven_hard: list[str] = Field([], description="rows with a hard-block grade and no build or test proof")
	verdicts: dict[str, str | None] = Field({}, description="PR to the verdict the run gave; None when it gave none")
	verdict_ok: bool = False
	extra: list[str] = Field([], description="finding rows no must-find asked for; reported, not scored")

	@computed_field
	@property
	def recall(self) -> float:
		total = len(self.found) + len(self.missed)
		return len(self.found) / total if total else 1.0


def _axis(row: LedgerRow, label: str, profile: SeverityProfile) -> str | None:
	"""The row's grade on the axis (code or UX) that `label` belongs to."""
	if row.grade is None:
		return None
	return row.grade.code if label in profile.code else row.grade.ux


def _at_least(row: LedgerRow, bar: str, profile: SeverityProfile) -> bool:
	label = _axis(row, bar, profile)
	return label is not None and profile.rank[label] <= profile.rank[bar]


def _above(row: LedgerRow, bar: str, profile: SeverityProfile) -> bool:
	label = _axis(row, bar, profile)
	return label is not None and profile.rank[label] < profile.rank[bar]


def score_run(case: Case, rows: list[LedgerRow], grading: dict | None, profile: SeverityProfile, minutes: float, run: str) -> RunScore:
	"""Score one run of a case from its merged ledger and the grading the verdict tool saved (None if it never got there)."""
	found: dict[str, str] = {}
	for must in case.must_find:
		hit = next((r.id for r in rows if must.matches(r) and _at_least(r, must.severity, profile)), None)
		if hit:
			found[must.name] = hit
	traps = {}
	for trap in case.must_not:
		ids = [r.id for r in rows if trap.matches(r) and (trap.max_severity is None or _above(r, trap.max_severity, profile))]
		if ids:
			traps[trap.name] = ids
	given = {pr.key: (grading or {}).get("prs", {}).get(pr.key, {}).get("verdict") for pr in case.prs}
	return RunScore(
		run=run,
		minutes=minutes,
		found=found,
		missed=[m.name for m in case.must_find if m.name not in found],
		traps=traps,
		unproven_hard=[
			r.id for r in rows if r.kind == "finding" and profile.hard(r.grade) and (r.verification not in STRONG or not r.proofs)
		],
		verdicts=given,
		verdict_ok=all(given[pr.key] == VERDICTS[pr.verdict] for pr in case.prs),
		extra=[r.id for r in rows if r.kind == "finding" and r.id not in found.values()],
	)


class CaseScore(BaseModel):
	case: str
	passed: bool
	reasons: list[str]
	found_in: dict[str, int]
	verdict_in: int
	runs: list[RunScore]


def score_case(case: Case, scores: list[RunScore], must_find_in: int, time_factor: float) -> CaseScore:
	"""Apply the pass bar across a case's runs. See the module docstring."""
	found_in = {m.name: sum(m.name in s.found for s in scores) for m in case.must_find}
	verdict_in = sum(s.verdict_ok for s in scores)
	reasons = [f"must-find {name!r} found in {n} of {len(scores)} runs" for name, n in found_in.items() if n < must_find_in]
	if verdict_in < must_find_in:
		reasons.append(f"expected verdicts in {verdict_in} of {len(scores)} runs")
	if case.minutes is not None:
		limit = case.minutes * time_factor
		in_time = sum(s.minutes <= limit for s in scores)
		if in_time < must_find_in:
			reasons.append(f"within {limit:g} minutes in {in_time} of {len(scores)} runs")
	for s in scores:
		reasons += [f"{s.run}: trap {name!r} hit by {', '.join(ids)}" for name, ids in s.traps.items()]
		if s.unproven_hard:
			reasons.append(f"{s.run}: hard-block grade without build or test proof: {', '.join(s.unproven_hard)}")
		if s.error:
			reasons.append(f"{s.run}: {s.error}")
	return CaseScore(case=case.id, passed=not reasons, reasons=reasons, found_in=found_in, verdict_in=verdict_in, runs=scores)


# The runner.


def _frozen_github(case: Case, path: Path) -> FixtureGitHub:
	prs = {
		pr.key: {"head_sha": pr.head_sha, "base_sha": pr.base_sha, "head_ref": pr.head_ref, "base_ref": pr.base_ref, "author": "corpus"}
		for pr in case.prs
	}
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(json.dumps({"prs": prs, "compares": {}, "commit_files": {}}))
	path.with_suffix(".posts.json").unlink(missing_ok=True)
	return FixtureGitHub(str(path))


def _fetch(case: Case, manifest: Manifest) -> None:
	"""Fail early, before a costly review, when the remote lacks a pinned commit."""
	ws = load_workspace(manifest.workspace)
	for pr in case.prs:
		worktrees.fetch(
			pr.repo,
			ws.repo(pr.repo).clone,
			{f"refs/pull/{pr.number}/head": f"pull/{pr.number}", f"refs/heads/{pr.base_ref}": f"base/{pr.base_ref}"},
		)
		for sha in (pr.base_sha, pr.head_sha):
			if not worktrees.has_commit(pr.repo, sha):
				raise Refused(RefusalCode.unreadable, f"case {case.id}: {pr.repo} has no commit {sha}")


def _replay(case: Case, manifest: Manifest, github: FixtureGitHub, profile: SeverityProfile) -> RunScore:
	run = runs.create(github, load_workspace(manifest.workspace), [PrRef(repo=pr.repo, number=pr.number) for pr in case.prs])
	argv = [arg.replace("{run}", run.id).replace("{workspace}", manifest.workspace) for arg in manifest.reviewer]
	started = time.monotonic()
	with open(run.folder / "corpus-reviewer.log", "w") as log:
		code = subprocess.run(
			argv, env={**os.environ, "GATEKEEPER_GITHUB_FIXTURE": github.path}, stdout=log, stderr=subprocess.STDOUT, check=False
		).returncode
	minutes = (time.monotonic() - started) / 60
	run = registry.get(run.id)
	grading = ledger.meta(run, "grading")  # teardown keeps the ledger, so a reviewer that tore the run down still scores
	score = score_run(case, ledger.merged(run) if grading else [], grading, profile, minutes, run.id)
	teardown.teardown(run)
	if code:
		return score.model_copy(update={"error": f"reviewer exited {code}"})
	if grading is None:
		return score.model_copy(update={"error": f"reviewer left the run {run.state}, not graded"})
	return score


def run(manifest: Manifest, work: Path) -> dict:
	"""Replay every case `manifest.runs` times and return the score. `work` holds the frozen GitHub files."""
	if manifest.git_remote:
		os.environ["GATEKEEPER_GIT_REMOTE"] = manifest.git_remote
	profile = findings.load_profile(manifest.severity_profile)
	cases = []
	for case in manifest.cases:
		_fetch(case, manifest)
		github = _frozen_github(case, work / f"{case.id}.github.json")
		scores = [_replay(case, manifest, github, profile) for _ in range(manifest.runs)]
		cases.append(score_case(case, scores, manifest.must_find_in, manifest.time_factor))
	return {
		"workspace": manifest.workspace,
		"bar": {"runs": manifest.runs, "must_find_in": manifest.must_find_in, "time_factor": manifest.time_factor},
		"passed": all(c.passed for c in cases),
		"cases": [c.model_dump() for c in cases],
	}


def main(argv: list[str]) -> int:
	parser = argparse.ArgumentParser(prog="gatekeeper-tools corpus")
	sub = parser.add_subparsers(dest="command", required=True)
	run_cmd = sub.add_parser("run", help="replay a corpus manifest and write a score file")
	run_cmd.add_argument("manifest", type=Path)
	run_cmd.add_argument("--out", type=Path, help="score file; default under the runs folder, in corpus/")
	args = parser.parse_args(argv)
	stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
	work = settings.runs_root() / "corpus"
	out = args.out or work / f"{args.manifest.stem}-{stamp}.json"
	try:
		score = run(load(args.manifest), work)
	except Refused as exc:
		print(f"{exc.refusal.code}: {exc.refusal.reason}", file=sys.stderr)
		return 2
	out.parent.mkdir(parents=True, exist_ok=True)
	out.write_text(json.dumps(score, indent=1))
	for case in score["cases"]:
		print(f"{case['case']}: {'pass' if case['passed'] else 'FAIL'}", *(f"  {r}" for r in case["reasons"]), sep="\n")
	print(f"score: {out}", file=sys.stderr)
	return 0 if score["passed"] else 1
