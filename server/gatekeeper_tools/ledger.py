"""The findings ledger of one run, kept in `<run folder>/ledger.sqlite`, and the §8.3 merge by root cause."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from itertools import combinations
from typing import Literal

from pydantic import BaseModel, Field

from gatekeeper_tools import draft, findings
from gatekeeper_tools.findings import (
	READ_FALLBACK,
	STRENGTH,
	Area,
	Finding,
	Grade,
	Location,
	MissingTest,
	Outcome,
	SecKind,
	SeverityProfile,
	Standard,
	Status,
	StoredProof,
	Verification,
)
from gatekeeper_tools.model import RefusalCode, Refused, Run

SCHEMA = """
CREATE TABLE IF NOT EXISTS findings (
	id TEXT PRIMARY KEY,
	seq INTEGER NOT NULL,
	finding TEXT NOT NULL,
	outcome TEXT NOT NULL,
	proofs TEXT NOT NULL,
	recorded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS amendments (
	n INTEGER PRIMARY KEY,
	id TEXT NOT NULL,
	reason TEXT NOT NULL,
	from_state TEXT NOT NULL,
	before TEXT NOT NULL,
	after TEXT NOT NULL,
	at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS merged (id TEXT PRIMARY KEY, seq INTEGER NOT NULL, row TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS drafts (
	n INTEGER PRIMARY KEY,
	pr TEXT NOT NULL,
	payload TEXT NOT NULL,
	payload_sha256 TEXT NOT NULL,
	marker TEXT NOT NULL,
	created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS posts (
	pr TEXT PRIMARY KEY,
	draft TEXT NOT NULL,
	payload_sha256 TEXT NOT NULL,
	event TEXT NOT NULL,
	head_sha TEXT NOT NULL,
	review_id INTEGER NOT NULL,
	url TEXT NOT NULL,
	posted_at TEXT NOT NULL
);
"""


@contextmanager
def connect(run: Run, write: bool = False):
	conn = sqlite3.connect(run.folder / "ledger.sqlite", timeout=30, isolation_level=None)
	conn.row_factory = sqlite3.Row
	try:
		conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
		for statement in SCHEMA.split(";"):
			if statement.strip():
				conn.execute(statement)
		yield conn
		conn.execute("COMMIT")
	except BaseException:
		if conn.in_transaction:
			conn.execute("ROLLBACK")
		raise
	finally:
		conn.close()


def _meta(conn: sqlite3.Connection, key: str):
	row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
	return None if row is None else json.loads(row["value"])


def _set_meta(conn: sqlite3.Connection, key: str, value) -> None:
	conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, json.dumps(value)))


def meta(run: Run, key: str):
	with connect(run) as conn:
		return _meta(conn, key)


def profile(run: Run, requested: str | None = None) -> SeverityProfile:
	"""The profile the ledger is graded on. The first recorded finding binds it."""
	bound = meta(run, "profile")
	if bound is not None and requested is not None and requested != bound:
		raise Refused(RefusalCode.bad_input, f"this run's ledger is graded on profile {bound}, not {requested}")
	return findings.load_profile(bound or requested or findings.DEFAULT_PROFILE)


class Recorded(BaseModel):
	finding: Finding
	outcome: Outcome
	proofs: list[StoredProof]


def record(run: Run, profile_name: str, f: Finding, outcome: Outcome, proofs: list[StoredProof]) -> None:
	"""Insert or replace one finding. A re-record keeps the finding's first place in the order."""
	with connect(run, write=True) as conn:
		conn.execute("INSERT OR IGNORE INTO meta VALUES ('profile', ?)", (json.dumps(profile_name),))
		if _meta(conn, "profile") != profile_name:
			raise Refused(RefusalCode.bad_input, f"this run's ledger is graded on profile {_meta(conn, 'profile')}, not {profile_name}")
		conn.execute(
			"""INSERT INTO findings VALUES (?, (SELECT COALESCE(MAX(seq), 0) + 1 FROM findings), ?, ?, ?, ?)
			ON CONFLICT(id) DO UPDATE SET finding = excluded.finding, outcome = excluded.outcome,
				proofs = excluded.proofs, recorded_at = excluded.recorded_at""",
			(
				f.id,
				f.model_dump_json(by_alias=True),
				outcome,
				json.dumps([p.model_dump() for p in proofs]),
				datetime.now(UTC).isoformat(),
			),
		)


def recorded(run: Run) -> list[Recorded]:
	with connect(run) as conn:
		rows = conn.execute("SELECT * FROM findings ORDER BY seq").fetchall()
	return [
		Recorded(finding=Finding.model_validate_json(r["finding"]), outcome=Outcome(r["outcome"]), proofs=json.loads(r["proofs"]))
		for r in rows
	]


class LedgerRow(BaseModel):
	"""One root cause after the merge. `grade` is None for questions and for candidates nobody replayed."""

	id: str
	members: list[str]
	kind: Literal["finding", "question"]
	status: Literal["open", "fixed"]
	grade: Grade | None
	ungraded: bool
	labels: list[str]
	repo: str = Field(description="The repo `location` is in")
	repos: list[str] = Field(description="Every member's repo; the row counts in each of their PRs")
	location: Location
	owning_area: Area
	verification: Verification
	checks: list[str]
	title: str
	trigger: str
	failure: str
	fix: str
	missing_test: MissingTest
	standard: Standard | None
	core_purpose: bool
	accepted_ticket: str | None
	asks_adr: bool
	proofs: list[StoredProof]
	private_notes: list[str]


class Pair(BaseModel):
	a: str
	b: str
	why: str


class Merge(BaseModel):
	rows: list[LedgerRow]
	pairs: list[Pair]
	downgraded: list[dict]
	absorbed: list[dict]
	dropped: list[dict]


def effective(r: Recorded, profile: SeverityProfile) -> tuple[Grade | None, list[str]]:
	"""The grade a finding carries into the merge, and the label that explains a cap."""
	f = r.finding
	if r.outcome is Outcome.graded:
		return f.severity, []
	if r.outcome is Outcome.needs_repro:
		return findings.clamp(f.severity, findings.caps(f), profile), ["read, not reproduced"]
	if r.outcome is Outcome.candidate and f.prefix in READ_FALLBACK:
		return findings.clamp(f.severity, findings.caps(f), profile), [READ_FALLBACK[f.prefix]]
	return None, []


def _overlap(a: Location, b: Location) -> bool | None:
	"""Whether two line ranges overlap; None when either names no line, so the match can't be decided."""
	if a.line is None or b.line is None:
		return None
	return a.line <= (b.end_line or b.line) and b.line <= (a.end_line or a.line)


def merge(rows: list[Recorded], profile: SeverityProfile) -> Merge:
	"""Group findings by root cause (§8.3). Undecidable matches come back as pairs, never as a guess."""
	active = [r for r in rows if r.outcome is not Outcome.dropped]
	by_id = {r.finding.id: r for r in active}
	parent = {i: i for i in by_id}

	def root(i: str) -> str:
		while parent[i] != i:
			i = parent[i]
		return i

	distinct: set[frozenset[str]] = set()
	for r in active:
		for other in r.finding.same_root_as + r.finding.distinct_from:
			if other not in by_id:
				raise Refused(RefusalCode.bad_input, f"{r.finding.id} links to {other}, which is not an open ledger row")
		distinct |= {frozenset((r.finding.id, other)) for other in r.finding.distinct_from}
		for other in r.finding.same_root_as:
			parent[root(r.finding.id)] = root(other)
	for a, b in combinations(active, 2):
		fa, fb = a.finding, b.finding
		same_file = (fa.repo, fa.location.path) == (fb.repo, fb.location.path)
		if same_file and frozenset((fa.id, fb.id)) not in distinct and _overlap(fa.location, fb.location):
			parent[root(fa.id)] = root(fb.id)
	pairs = []
	for a, b in combinations(active, 2):
		fa, fb = a.finding, b.finding
		if fa.repo != fb.repo or root(fa.id) == root(fb.id) or frozenset((fa.id, fb.id)) in distinct:
			continue
		if fa.location.path == fb.location.path and _overlap(fa.location, fb.location) is None:
			pairs.append(Pair(a=fa.id, b=fb.id, why=f"same file {fa.location.path}, and one names no line"))
		elif fa.check[0] == fb.check[0]:
			pairs.append(Pair(a=fa.id, b=fb.id, why=f"same root check {fa.check[0]} at different places"))
	groups: dict[str, list[Recorded]] = {}
	for r in active:
		groups.setdefault(root(r.finding.id), []).append(r)
	out = Merge(rows=[], pairs=pairs, downgraded=[], absorbed=[], dropped=[])
	for r in rows:
		if r.outcome is Outcome.dropped:
			out.dropped.append({"id": r.finding.id, "reason": r.finding.dropped_reason})
	for members in groups.values():
		row = _combine(members, profile)
		out.rows.append(row)
		out.absorbed += [{"id": m, "into": row.id} for m in row.members if m != row.id]
		for m in members:
			grade, labels = effective(m, profile)
			if grade is not None and grade != m.finding.severity:
				out.downgraded.append({"id": m.finding.id, "from": str(m.finding.severity), "to": str(grade), "why": labels[0]})
	return out


def _combine(members: list[Recorded], profile: SeverityProfile) -> LedgerRow:
	graded = [(m, *effective(m, profile)) for m in members]
	unranked = len(profile.rank)

	def strength(item) -> tuple[int, int]:
		m, grade, _ = item
		top = profile.top(grade.labels) if grade else None
		return STRENGTH.index(m.finding.verification), profile.rank[top] if top else unranked

	rep = min(graded, key=strength)[0].finding
	grades = [g for _, g, _ in graded if g is not None]
	issues = [m for m in members if m.outcome is not Outcome.question]
	codes = [g.code for g in grades if g.code]
	uxs = [g.ux for g in grades if g.ux]
	checks = list(dict.fromkeys(c for f in [rep, *(m.finding for m in members)] for c in f.check))
	proofs = list({p.path: p for m in members for p in m.proofs}.values())
	return LedgerRow(
		id=rep.id,
		members=[m.finding.id for m in members],
		kind="finding" if issues else "question",
		status="fixed" if issues and all(m.finding.status is Status.fixed for m in issues) else "open",
		grade=Grade(code=profile.top(codes), ux=profile.top(uxs)) if grades else None,
		ungraded=bool(issues) and not grades,
		labels=list(dict.fromkeys(label for _, _, labels in graded for label in labels)),
		repo=rep.repo,
		repos=list(dict.fromkeys([rep.repo, *(m.finding.repo for m in members)])),
		location=rep.location,
		owning_area=Area.security if any(m.finding.security for m in members) else rep.owning_area,
		verification=rep.verification,
		checks=checks,
		title=rep.title,
		trigger=rep.trigger,
		failure=rep.failure,
		fix=rep.fix,
		missing_test=rep.missing_test,
		standard=rep.standard or next((m.finding.standard for m in members if m.finding.standard), None),
		core_purpose=any(m.finding.core_purpose for m in members),
		accepted_ticket=next((m.finding.accepted_ticket for m in members if m.finding.accepted_ticket), None),
		asks_adr=any(m.finding.security and m.finding.security.kind is SecKind.design_flaw for m in members),
		proofs=proofs,
		private_notes=[m.finding.private_note for m in members if m.finding.private_note],
	)


def recheck(run: Run, rows: list[Recorded], seen: dict[str, list[str]]) -> None:
	"""The gate again at merge time: every live proof still on the current head, every proof file unchanged."""
	stale = [
		r.finding.id
		for r in rows
		if r.outcome is not Outcome.dropped and any(sha != seen[repo][-1] for repo, sha in r.finding.proven_at.items())
	]
	if stale:
		raise Refused(RefusalCode.stale_proof, f"proven on an older head, re-verify first: {', '.join(stale)}")
	for r in rows:
		for p in r.proofs if r.outcome is not Outcome.dropped else []:
			findings.hash_proof(r.finding.id, run.folder, findings.ProofRef(path=p.path, sha256=p.sha256))


def _replace_merged(conn: sqlite3.Connection, rows: list[LedgerRow]) -> None:
	conn.execute("DELETE FROM merged")
	conn.executemany("INSERT INTO merged VALUES (?, ?, ?)", [(r.id, i, r.model_dump_json(by_alias=True)) for i, r in enumerate(rows)])


def save_merge(run: Run, rows: list[LedgerRow], areas: dict[str, str]) -> None:
	with connect(run, write=True) as conn:
		_replace_merged(conn, rows)
		_set_meta(conn, "areas", areas)


class Amendment(BaseModel):
	"""One change to a finding after the merge: why, the run state it was made in, and the finding before and after."""

	n: int
	id: str
	reason: str
	from_state: str
	before: Recorded
	after: Recorded
	at: str


def amend(run: Run, before: Recorded, after: Recorded, rows: list[LedgerRow], reason: str, from_state: str) -> int:
	"""Replace one finding after the merge, in one transaction: the finding, its audit row, the new merge, and the grading
	dropped, so `verdict` must run again. Returns the audit row's number."""
	with connect(run, write=True) as conn:
		conn.execute(
			"UPDATE findings SET finding = ?, outcome = ?, proofs = ?, recorded_at = ? WHERE id = ?",
			(after.finding.model_dump_json(by_alias=True), after.outcome, json.dumps([p.model_dump() for p in after.proofs]),
				datetime.now(UTC).isoformat(), after.finding.id),
		)
		n = conn.execute(
			"INSERT INTO amendments (id, reason, from_state, before, after, at) VALUES (?, ?, ?, ?, ?, ?)",
			(after.finding.id, reason, from_state, before.model_dump_json(by_alias=True), after.model_dump_json(by_alias=True), datetime.now(UTC).isoformat()),
		).lastrowid
		_replace_merged(conn, rows)
		conn.execute("DELETE FROM meta WHERE key = 'grading'")
	return n


def amendments(run: Run) -> list[Amendment]:
	with connect(run) as conn:
		rows = conn.execute("SELECT * FROM amendments ORDER BY n").fetchall()
	return [Amendment(**{**dict(r), "before": Recorded.model_validate_json(r["before"]), "after": Recorded.model_validate_json(r["after"])}) for r in rows]


def merged(run: Run) -> list[LedgerRow]:
	with connect(run) as conn:
		rows = conn.execute("SELECT row FROM merged ORDER BY seq").fetchall()
	return [LedgerRow.model_validate_json(r["row"]) for r in rows]


def save_grading(run: Run, grading: dict) -> None:
	with connect(run, write=True) as conn:
		_set_meta(conn, "grading", grading)


def save_draft(run: Run, pr: str, payload: dict) -> tuple[str, str, str]:
	"""Store a draft as the exact text its sha256 is taken of. Returns its ID, that sha256, and the marker for the body."""
	text = draft.canonical(payload)
	sha = draft.digest(text)
	with connect(run, write=True) as conn:
		n = conn.execute("SELECT COALESCE(MAX(n), 0) + 1 FROM drafts").fetchone()[0]
		draft_id = f"d{n}"
		mark = draft.marker(run.id, draft_id, sha)
		conn.execute("INSERT INTO drafts VALUES (?, ?, ?, ?, ?, ?)", (n, pr, text, sha, mark, datetime.now(UTC).isoformat()))
	return draft_id, sha, mark


class StoredDraft(BaseModel):
	id: str
	pr: str
	payload: str = Field(description="The exact text `payload_sha256` was taken of")
	payload_sha256: str
	marker: str


def latest_draft(run: Run, pr: str) -> StoredDraft | None:
	with connect(run) as conn:
		row = conn.execute("SELECT * FROM drafts WHERE pr = ? ORDER BY n DESC LIMIT 1", (pr,)).fetchone()
	if row is None:
		return None
	return StoredDraft(id=f"d{row['n']}", pr=pr, payload=row["payload"], payload_sha256=row["payload_sha256"], marker=row["marker"])


class Post(BaseModel):
	"""The one review a PR got from this run."""

	pr: str
	draft: str
	payload_sha256: str
	event: str
	head_sha: str
	review_id: int
	url: str


def save_post(run: Run, post: Post) -> None:
	"""Record a post once. A PR keeps its first post, so a retry cannot replace it."""
	with connect(run, write=True) as conn:
		conn.execute(
			"INSERT OR IGNORE INTO posts VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
			(post.pr, post.draft, post.payload_sha256, post.event, post.head_sha, post.review_id, post.url, datetime.now(UTC).isoformat()),
		)


def posts(run: Run) -> dict[str, Post]:
	with connect(run) as conn:
		rows = conn.execute("SELECT * FROM posts").fetchall()
	return {r["pr"]: Post(**{k: r[k] for k in Post.model_fields}) for r in rows}
