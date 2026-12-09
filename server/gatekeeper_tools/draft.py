"""Render one PR review (body plus inline comments) from the merged ledger, and fix the hash of its exact payload.

The payload is `{commit_id, body, comments}` without the marker. Its sha256 is what the person approves and what
`post_review` checks. The marker `<!-- gatekeeper:run=<id> draft=<id> sha=<payload sha256> -->` goes under the body
when posted, so a retry can find a review that already landed.
"""

import hashlib
import json
import re
from typing import TYPE_CHECKING

from gatekeeper_tools.findings import STRENGTH, SeverityProfile
from gatekeeper_tools.github import PrFile
from gatekeeper_tools.model import PrState

if TYPE_CHECKING:
	from gatekeeper_tools.ledger import LedgerRow
	from gatekeeper_tools.verdict import Verdict

HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
EVENT = {"Ready to merge": "APPROVE", "Changes needed (do not merge)": "REQUEST_CHANGES"}


def marker(run_id: str, draft_id: str, payload_sha256: str) -> str:
	return f"<!-- gatekeeper:run={run_id} draft={draft_id} sha={payload_sha256} -->"


def canonical(payload: dict) -> str:
	"""The one text of a payload that is stored and hashed."""
	return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def digest(text: str) -> str:
	return hashlib.sha256(text.encode()).hexdigest()


def diff_lines(patch: str | None) -> dict[int, int]:
	"""New-side line numbers a review comment can sit on, each mapped to its hunk."""
	lines: dict[int, int] = {}
	hunk, n = -1, 0
	for raw in (patch or "").splitlines():
		if m := HUNK.match(raw):
			hunk, n = hunk + 1, int(m[1])
		elif not raw.startswith(("-", "\\")):
			lines[n] = hunk
			n += 1
	return lines


def _anchor(row: "LedgerRow", lines: dict[int, int]) -> dict | None:
	loc = row.location
	if not loc.on_diff or loc.line not in lines:
		return None
	if loc.end_line and loc.end_line != loc.line and lines.get(loc.end_line) == lines[loc.line]:
		return {"start_line": loc.line, "start_side": "RIGHT", "line": loc.end_line, "side": "RIGHT"}
	return {"line": loc.line, "side": "RIGHT"}


def _headline(row: "LedgerRow", profile: SeverityProfile) -> str:
	where = f"`{row.location.path}:{row.location.line}`" if row.location.line else f"`{row.location.path}`"
	cap = f" ({', '.join(row.labels)})" if row.labels else ""
	if row.kind == "question":
		return f"**question (non-blocking): {row.title}** ({where}){cap}"
	if not profile.blocks(row.grade, row.core_purpose):
		state = "non-blocking"
	elif not profile.blocks(row.grade, False):
		state = "blocking, core purpose"
	else:
		state = "blocking"
	return f"**{row.grade}, issue ({state}): {row.title}** ({where}){cap}"


def _detail(row: "LedgerRow") -> list[str]:
	t = row.missing_test
	parts = [
		f"**Trigger:** {row.trigger}",
		f"**Failure:** {row.failure}",
		f"**Fix:** {row.fix}",
		f"**Missing test:** in `{t.where}`: {t.input}; assert {t.assert_}.",
	]
	if row.standard:
		parts.append(f"**Standard:** {row.standard.url}: {row.standard.rule}")
	if row.asks_adr:
		parts.append("Please record this design decision in an ADR.")
	return parts


def render(
	pr: PrState,
	rows: list["LedgerRow"],
	result: "Verdict",
	claim: str,
	trivial: bool,
	profile: SeverityProfile,
	files: list[PrFile],
	paired: list[str],
) -> tuple[dict, list[dict]]:
	"""The review payload for one PR, and the findings that could not sit on a diff line (moved into the body).

	`rows` are the rows with a member in this PR's repo. A row placed in another repo goes into the body.
	"""
	diff = {f.path: diff_lines(f.patch) for f in files}
	posted = [r for r in rows if r.kind == "question" or any(label in profile.posted for label in r.grade.labels)]

	def order(r: "LedgerRow") -> tuple[int, int, int]:
		top = profile.top(r.grade.labels) if r.grade else None
		return (r.kind == "question", profile.rank[top] if top else 0, STRENGTH.index(r.verification))

	posted.sort(key=order)
	fixed = [r for r in posted if r.status == "fixed"]
	live = [r for r in posted if r.status == "open"]
	minor = [r for r in live if r.kind == "question" or (not profile.blocks(r.grade, r.core_purpose) and profile.top(r.grade.labels) in profile.minor)]
	comments, moved = [], []

	def item(r: "LedgerRow") -> list[str]:
		anchor = _anchor(r, diff.get(r.location.path, {})) if r.repo == pr.repo else None
		line = f"- {_headline(r, profile)}. {r.failure}"
		if anchor is not None:
			comments.append({"path": r.location.path, **anchor, "body": "\n\n".join([_headline(r, profile), *_detail(r)])})
			return [line]
		if r.repo != pr.repo:
			why = f"in {r.repo}, not this PR"
		else:
			why = "marked off the diff" if not r.location.on_diff else "line is not on the diff"
		moved.append({"id": r.id, "path": r.location.path, "line": r.location.line, "why": why})
		return [line, *(f"  - {part}" for part in _detail(r))]

	if trivial:
		claim_line = "skipped: trivial"
	elif claim == "proven":
		claim_line = "proven on this head"
	else:
		claim_line = f"not proven ({claim})"
	body = [f"**Gatekeeper review (head `{pr.head_sha[:7]}`)**", "", f"**Verdict:** {result.verdict}", "", f"**Core claim:** {claim_line}"]
	if fixed:
		body += ["", "**Fixed**", *(f"- {r.title} (`{r.location.path}`)" for r in fixed)]
	main = [r for r in live if r not in minor]
	if main:
		body += ["", "**New**", *(line for r in main for line in item(r))]
	if minor:
		body += ["", f"<details><summary>Minor ({len(minor)})</summary>", "", *(line for r in minor for line in item(r)), "", "</details>"]
	if result.notes or paired:
		body += ["", *result.notes, *(f"Paired review: `{key}`." for key in paired)]
	payload = {"commit_id": pr.head_sha, "body": "\n".join(body), "comments": comments}
	return payload, moved


def suggested_event(result: "Verdict") -> str:
	return EVENT[result.verdict]
