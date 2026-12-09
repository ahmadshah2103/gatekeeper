"""A helper's finding (design plan §8.1), the severity profile it is graded on (§8.4), and the evidence gate (§8.2)."""

import hashlib
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import Annotated, Literal, NamedTuple

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from gatekeeper_tools.model import RefusalCode, Refused, RepoSlug, Sha

PROFILES_FILE = Path(__file__).parent / "data" / "severity_profiles.yml"
DEFAULT_PROFILE = "v2"
PREFIXES = ("CODE", "UX", "ARCH", "SEC", "STRESS", "G10", "TLA", "BOMB", "GATE", "SG", "HYP", "SCH", "AP")
# Tool output that stays ungraded until replayed on the build or confirmed by a failing test.
CANDIDATES = {"BOMB", "GATE", "SG", "HYP", "SCH", "TLA"}
# Candidates that, still unreplayed at merge, are graded as `read` instead of staying ungraded.
READ_FALLBACK = {"BOMB": "not replayed", "TLA": "read, not reproduced"}
MEDIA = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".webm", ".mov"}

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class SeverityProfile(BaseModel):
	"""Severity labels as data. Every rule reads these sets, so no code branches on a profile's name."""

	model_config = ConfigDict(frozen=True)
	name: str
	code: tuple[str, ...]
	ux: tuple[str, ...]
	blocking: frozenset[str]
	core_purpose_blocking: frozenset[str]
	hard_block: frozenset[str]
	minor: frozenset[str]
	posted: frozenset[str]
	issue_types: bool
	rank: dict[str, int]

	def top(self, labels: list[str]) -> str | None:
		return min(labels, key=self.rank.__getitem__, default=None)

	def hard(self, grade: "Grade | None") -> bool:
		return grade is not None and any(label in self.hard_block for label in grade.labels)

	def blocks(self, grade: "Grade | None", core_purpose: bool) -> bool:
		if grade is None:
			return False
		return any(label in self.blocking for label in grade.labels) or (core_purpose and grade.code in self.core_purpose_blocking)


@cache
def _profiles() -> dict:
	return yaml.safe_load(PROFILES_FILE.read_text())


def load_profile(name: str) -> SeverityProfile:
	doc = _profiles()
	raw = doc["profiles"].get(name)
	if raw is None:
		raise Refused(RefusalCode.bad_input, f"no severity profile {name!r}; known: {', '.join(doc['profiles'])}")
	labels = [*raw["code"], *raw["ux"]]
	return SeverityProfile(
		name=name,
		code=raw["code"],
		ux=raw["ux"],
		blocking=raw["blocking"],
		core_purpose_blocking=raw["core_purpose_blocking"],
		hard_block=raw["hard_block"],
		minor=raw["minor"],
		posted=labels if raw["posted"] == "all" else raw["posted"],
		issue_types=raw["issue_types"],
		rank={label: i for i, label in enumerate(doc["rank_order"])},
	)


class Strict(BaseModel):
	model_config = ConfigDict(extra="forbid")


class Verification(StrEnum):
	"""Strongest first."""

	verified_on_build = "verified_on_build"
	tested = "tested"
	read = "read"
	inferred = "inferred"


STRONG = {Verification.verified_on_build, Verification.tested}
STRENGTH = list(Verification)


class Area(StrEnum):
	code = "code"
	ux = "ux"
	architecture = "architecture"
	security = "security"
	master = "master"


class Status(StrEnum):
	open = "open"
	fixed = "fixed"
	dropped = "dropped"


class Location(Strict):
	path: Text
	line: int | None = Field(None, ge=1)
	end_line: int | None = Field(None, ge=1)
	on_diff: bool

	@model_validator(mode="after")
	def _range(self):
		if self.end_line is not None and (self.line is None or self.end_line < self.line):
			raise ValueError("end_line needs a line at or before it")
		return self


class Grade(Strict):
	code: str | None = None
	ux: str | None = None

	@model_validator(mode="after")
	def _some(self):
		if self.code is None and self.ux is None:
			raise ValueError("give a code grade, a UX grade, or both")
		return self

	@property
	def labels(self) -> list[str]:
		return [label for label in (self.code, self.ux) if label is not None]

	def __str__(self) -> str:
		return " / ".join(self.labels)


class MissingTest(Strict):
	where: Text
	input: Text
	assert_: Text = Field(alias="assert")


class Standard(Strict):
	url: Annotated[str, StringConstraints(pattern=r"^https?://\S+$")]
	rule: Text


class ProofRef(Strict):
	path: Text = Field(description="Inside the run folder; relative paths are taken from it")
	sha256: str | None = Field(None, description="Optional; refused when the file's hash differs")


class StoredProof(BaseModel):
	path: str
	sha256: str
	bytes: int


class UxApp(Strict):
	app: Text
	link_or_path: Text
	how: Text


class UxEvidence(Strict):
	apps: list[UxApp] = Field(min_length=3, max_length=3)
	rationale: Text


class SecKind(StrEnum):
	vulnerability = "vulnerability"
	control_gap = "control_gap"
	insecure_default = "insecure_default"
	design_flaw = "design_flaw"


class Certainty(StrEnum):
	confirmed = "confirmed"
	traced = "traced"
	needs_validation = "needs_validation"


class Security(Strict):
	kind: SecKind
	certainty: Certainty
	confidence: int = Field(ge=0, le=10)
	fp_filter: dict = {}
	replay: Literal["confirm", "downgrade", "reject", "n/a"] = "n/a"
	sensitive_tier: int | None = Field(None, ge=1, description="Tier of the sensitive path the finding reaches, if any")
	removed_control: bool = Field(False, description="The PR removes a control the base had")
	broken_invariant: bool = Field(False, description="Design flaw that breaks a written invariant")
	lethal_trifecta: bool = Field(False, description="Design flaw that forms a lethal trifecta")


class Finding(Strict):
	id: Annotated[str, StringConstraints(pattern=rf"^({'|'.join(PREFIXES)})-[1-9][0-9]*$")]
	title: Text
	check: list[Text] = Field(min_length=1, description="Check IDs, root cause first")
	owning_area: Area
	repo: RepoSlug
	location: Location
	severity: Grade
	trigger: Text
	failure: Text
	fix: Text
	missing_test: MissingTest
	standard: Standard | None = None
	verification: Verification
	proven_at: dict[RepoSlug, Sha] = Field(min_length=1, description="Repo to the full head SHA the proof ran on")
	proof: list[ProofRef] = []
	ux_evidence: UxEvidence | None = None
	taste: bool = Field(False, description="A taste-based UX point; it goes out as a non-blocking question")
	security: Security | None = None
	issue_type: Text | None = None
	related: list[str] = []
	same_root_as: list[str] = Field([], description="IDs that share this finding's root cause; merged with it")
	distinct_from: list[str] = Field([], description="IDs the master has judged not to be duplicates of this one")
	core_purpose: bool = Field(False, description="Breaks the PR's stated core purpose")
	accepted_ticket: Text | None = None
	status: Status = Status.open
	dropped_reason: Text | None = None
	private_note: str | None = None

	@property
	def prefix(self) -> str:
		return self.id.split("-")[0]

	@model_validator(mode="after")
	def _shape(self):
		if (self.prefix == "AP") != (self.owning_area is Area.master):
			raise ValueError("AP findings, and only they, belong to master")
		if (self.owning_area is Area.security or self.prefix == "SEC") != (self.security is not None):
			raise ValueError("a SEC- or security-area finding needs a security block, and only such a finding has one")
		if (self.status is Status.dropped) != (self.dropped_reason is not None):
			raise ValueError("dropped_reason goes with status dropped, and only with it")
		if self.status is Status.fixed and self.verification not in STRONG:
			raise ValueError("a fixed finding needs its fix verified on the build or by a test")
		if self.repo not in self.proven_at:
			raise ValueError(f"proven_at must name the finding's own repo {self.repo}")
		return self


class Outcome(StrEnum):
	graded = "graded"
	needs_repro = "needs_repro"
	candidate = "candidate"
	question = "question"
	dropped = "dropped"


class Cap(NamedTuple):
	"""The highest grade the evidence allows on each axis; None leaves that axis uncapped."""

	code: str | None
	ux: str | None


READ_CAP = Cap("P1", "U2")


def security_cap(sec: Security) -> Cap:
	if sec.certainty is Certainty.confirmed:
		return Cap(None, None) if sec.kind is SecKind.vulnerability and sec.replay == "confirm" else Cap("P1", None)
	if sec.kind is SecKind.vulnerability:
		return Cap("P1", None)
	if sec.kind is SecKind.design_flaw:
		strong = sec.broken_invariant or sec.lethal_trifecta
	else:
		strong = (sec.sensitive_tier is not None and sec.sensitive_tier <= 2) or sec.removed_control
	return Cap("P1" if strong else "P2", None)


def caps(f: Finding) -> list[Cap]:
	out = [READ_CAP] if f.verification is Verification.read else []
	return out + ([security_cap(f.security)] if f.security else [])


def clamp(grade: Grade, limits: list[Cap], profile: SeverityProfile) -> Grade:
	rank = profile.rank
	code, ux = grade.code, grade.ux
	for cap in limits:
		if code and cap.code and rank[code] < rank[cap.code]:
			code = cap.code
		if ux and cap.ux and rank[ux] < rank[cap.ux]:
			ux = cap.ux
	return Grade(code=code, ux=ux)


def gate(f: Finding, profile: SeverityProfile, known_checks: set[str] | None = None) -> Outcome:
	"""The §8.2 evidence gate. Refuses what may not enter the ledger, and says what the rest becomes.

	`known_checks` is the ownership and pitfall index; None skips the check until profiles load it (P1-2).
	"""
	if f.status is Status.dropped:
		return Outcome.dropped
	for label, allowed in ((f.severity.code, profile.code), (f.severity.ux, profile.ux)):
		if label is not None and label not in allowed:
			raise Refused(RefusalCode.bad_input, f"{f.id}: {label} is not one of {', '.join(allowed)} in profile {profile.name}")
	if profile.issue_types and f.issue_type is None:
		raise Refused(RefusalCode.bad_input, f"{f.id}: profile {profile.name} needs an issue_type")
	unknown = [c for c in f.check if known_checks is not None and c not in known_checks]
	if unknown:
		raise Refused(RefusalCode.unknown_check, f"{f.id}: no check {', '.join(unknown)} in the ownership file or pitfall index")
	if any(c.startswith("PF-") for c in f.check) and not (f.location.on_diff and f.location.line):
		raise Refused(RefusalCode.pitfall_off_diff, f"{f.id} cites a pitfall but names no diff line; keep it as a checklist note")
	if f.security and f.security.confidence < 5:
		raise Refused(RefusalCode.bad_input, f"{f.id} has security confidence {f.security.confidence}; below 5 is not a finding")
	if f.verification is Verification.inferred:
		return Outcome.question
	if f.security and (f.security.certainty is Certainty.needs_validation or f.security.confidence < 8):
		return Outcome.question
	if f.verification in STRONG and not f.proof:
		raise Refused(RefusalCode.bad_proof, f"{f.id} is {f.verification} but lists no proof file")
	if f.verification is Verification.read and f.location.line is None:
		raise Refused(RefusalCode.bad_input, f"{f.id} is read but cites no exact line")
	if f.severity.ux and not any(Path(p.path).suffix.lower() in MEDIA for p in f.proof):
		raise Refused(RefusalCode.ux_no_screenshot, f"{f.id} has a UX grade but no screenshot or recording at the head")
	if f.prefix in CANDIDATES and f.verification not in STRONG:
		return Outcome.candidate
	if f.taste:
		if f.severity.ux in profile.blocking:
			raise Refused(RefusalCode.taste_graded, f"{f.id} is a taste point graded {f.severity.ux}; send it as a non-blocking question")
		if f.ux_evidence is None:
			raise Refused(RefusalCode.bad_input, f"{f.id} is a taste point without three comparable apps")
		return Outcome.question
	allowed = clamp(f.severity, caps(f), profile)
	if f.severity == allowed:
		return Outcome.graded
	within_security = f.security is None or f.severity == clamp(f.severity, [security_cap(f.security)], profile)
	if f.verification is Verification.read and profile.hard(f.severity) and within_security:
		return Outcome.needs_repro
	raise Refused(RefusalCode.over_cap, f"{f.id} is graded {f.severity}, but its evidence allows at most {allowed}")


def check_run(f: Finding, folder: Path, seen: dict[str, list[str]]) -> list[StoredProof]:
	"""Checks against the run: proven_at names heads this run has seen and the current one, and proofs sit in the run folder."""
	for repo, sha in f.proven_at.items():
		heads = seen.get(repo)
		if heads is None:
			raise Refused(RefusalCode.bad_input, f"{f.id}: {repo} is not a repo of this run")
		if sha not in heads:
			raise Refused(RefusalCode.unseen_sha, f"{f.id}: {sha} is not a head this run has seen on {repo}")
		if sha != heads[-1] and f.status is not Status.dropped:
			raise Refused(RefusalCode.stale_proof, f"{f.id}: proven at {sha[:12]}, but {repo} is now at {heads[-1][:12]}; re-verify first")
	return [hash_proof(f.id, folder, ref) for ref in f.proof]


def hash_proof(owner: str, folder: Path, ref: ProofRef) -> StoredProof:
	root = folder.resolve()
	target = (root / ref.path).resolve()
	if not target.is_relative_to(root):
		raise Refused(RefusalCode.bad_proof, f"{owner}: proof {ref.path} is outside the run folder")
	if not target.is_file():
		raise Refused(RefusalCode.bad_proof, f"{owner}: proof {ref.path} does not exist")
	with target.open("rb") as fh:
		digest = hashlib.file_digest(fh, "sha256").hexdigest()
	if ref.sha256 is not None and ref.sha256 != digest:
		raise Refused(RefusalCode.bad_proof, f"{owner}: proof {ref.path} has changed since it was hashed")
	return StoredProof(path=str(target.relative_to(root)), sha256=digest, bytes=target.stat().st_size)
