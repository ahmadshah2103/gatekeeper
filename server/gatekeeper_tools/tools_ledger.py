"""Tools that record findings, merge them, grade the run, and draft the reviews."""

from typing import Annotated

from pydantic import WithJsonSchema

from gatekeeper_tools import cimode, draft, findings, github, learn, ledger, registry, runs, settings
from gatekeeper_tools.app import mcp, refusing
from gatekeeper_tools.findings import Finding, Outcome, Status
from gatekeeper_tools.model import PrRef, Refusal, RefusalCode, Refused, Run, RunState, ToolResult
from gatekeeper_tools.verdict import AreaStatus, ClaimStatus, Verdict, per_pr


def _inline(schema: dict) -> dict:
	"""Resolve `$defs` references in place, so the schema can sit under one tool argument."""
	defs = schema.pop("$defs", {})

	def walk(node):
		if isinstance(node, dict):
			ref = node.get("$ref")
			own = {k: walk(v) for k, v in node.items() if k != "$ref"}
			return {**walk(defs[ref.rsplit("/", 1)[1]]), **own} if ref else own
		return [walk(v) for v in node] if isinstance(node, list) else node

	return walk(schema)


# Parsed inside the tool, so a malformed finding comes back as a `bad_input` refusal like every other refusal.
FindingArg = Annotated[dict, WithJsonSchema(_inline(Finding.model_json_schema(by_alias=True)))]

OUTCOME_SUMMARY = {
	Outcome.graded: "recorded",
	Outcome.needs_repro: "recorded as needs_repro: send it back for a repro, or merge caps it as read, not reproduced",
	Outcome.candidate: "recorded as an ungraded candidate: replay it or confirm it with a failing test before the verdict",
	Outcome.question: "recorded as an author question, never a finding",
	Outcome.dropped: "recorded as dropped",
}


def _pr_key(repo: str, number: int) -> str:
	return f"{repo}#{number}"


# Helpers start once health passes. The first finding, or a merge with none, moves a healthy run to helpers.
HELPER_STATES = (RunState.healthy, RunState.helpers)


def _to_helpers(current: Run) -> None:
	if current.state is RunState.healthy:
		registry.advance(current.id, RunState.helpers)


@mcp.tool()
@refusing
def record_finding(run: str, finding: FindingArg, profile: str | None = None) -> ToolResult:
	"""Record one helper finding through the evidence gate. Recording an ID again replaces it: use that to add a repro,
	mark a fix, drop a finding, or link duplicates. The first finding binds the run's severity profile; `profile`
	defaults to the bound one, else v2."""
	current = registry.require(run, *HELPER_STATES)
	graded_on = ledger.profile(current, profile)
	r = _through_gate(current, Finding.model_validate(finding), graded_on)
	ledger.record(current, graded_on.name, r.finding, r.outcome, r.proofs)
	_to_helpers(current)
	return ToolResult(
		ok=True,
		summary=f"{r.finding.id} {_outcome_summary(r)}",
		data={"id": r.finding.id, "outcome": r.outcome, "proofs": [p.model_dump() for p in r.proofs]},
	)


def _through_gate(current: Run, f: Finding, graded_on: findings.SeverityProfile) -> ledger.Recorded:
	"""The evidence gate and the run checks, then any learned suppression, which records the finding as dropped and names it."""
	outcome = findings.gate(f, graded_on)
	proofs = findings.check_run(f, current.folder, registry.seen_shas(current.id))
	hit = None if outcome is Outcome.dropped else learn.suppressing(current.workspace, f, graded_on)
	if hit:
		f = f.model_copy(update={"status": Status.dropped, "dropped_reason": f"{learn.SUPPRESSED}{hit.id} until {hit.expires}"})
		outcome = Outcome.dropped
	return ledger.Recorded(finding=f, outcome=outcome, proofs=proofs)


def _outcome_summary(r: ledger.Recorded) -> str:
	suppressed = r.finding.dropped_reason or ""
	return OUTCOME_SUMMARY[r.outcome] + (f" ({suppressed})" if suppressed.startswith(learn.SUPPRESSED) else "")


def _merge(current: Run, rows: list[ledger.Recorded]) -> ledger.Merge | ToolResult:
	"""The merge by root cause after the gate's recheck, or the refusal for pairs it cannot decide or unreplayed candidates."""
	ledger.recheck(current, rows, registry.seen_shas(current.id))
	result = ledger.merge(rows, ledger.profile(current))
	if result.pairs:
		reason = "possible duplicates; link each pair with same_root_as or distinct_from and merge again"
		return ToolResult(
			ok=False,
			summary=reason,
			data={"pairs": [p.model_dump() for p in result.pairs]},
			refusal=Refusal(code=RefusalCode.possible_duplicate, reason=reason),
		)
	outcomes = {r.finding.id: r.outcome for r in rows}
	ungraded = [m for r in result.rows if r.ungraded for m in r.members if outcomes[m] is Outcome.candidate]
	if ungraded:
		raise Refused(RefusalCode.ungraded, f"replay or drop these candidates first: {', '.join(ungraded)}")
	return result


@mcp.tool()
@refusing
def ledger_merge(run: str, areas: dict[str, AreaStatus]) -> ToolResult:
	"""Merge the ledger by root cause once every required area has returned or is marked not reviewed.
	`areas` maps each required area to ran, not_reviewed, or pending."""
	current = registry.require(run, *HELPER_STATES)
	pending = [name for name, status in areas.items() if status is AreaStatus.pending]
	if pending:
		raise Refused(RefusalCode.areas_pending, f"required areas still running: {', '.join(pending)}")
	result = _merge(current, ledger.recorded(current))
	if isinstance(result, ToolResult):
		return result
	ledger.save_merge(current, result.rows, dict(areas))
	_to_helpers(current)
	registry.advance(run, RunState.merged)
	return ToolResult(
		ok=True,
		summary=f"{len(result.rows)} row(s) by root cause",
		data={
			"rows": [
				{
					"id": r.id,
					"members": r.members,
					"kind": r.kind,
					"area": r.owning_area,
					"grade": str(r.grade or ""),
					"ungraded": r.ungraded,
					"labels": r.labels,
				}
				for r in result.rows
			],
			"downgraded": result.downgraded,
			"absorbed": result.absorbed,
			"dropped": result.dropped,
		},
	)


# After the merge, a finding changes only through amend_finding. A posted review is final, so nothing changes after a post.
AMEND_STATES = (RunState.merged, RunState.graded, RunState.drafted, RunState.approved)


@mcp.tool()
@refusing
def amend_finding(run: str, finding_id: str, changes: dict, reason: str) -> ToolResult:
	"""Change one recorded finding after ledger_merge, for example `{"accepted_ticket": "ACME-12"}` for a blocker the person
	accepts as tracked work, or a corrected title, fix or grade. `changes` holds the top-level fields to replace, as
	record_finding takes them; the finding passes the same evidence gate again.

	The ledger is merged again and the grading is dropped: a graded, drafted or approved run goes back to merged, so call
	verdict and then draft_review again. Every amendment keeps an audit row with the reason and the finding before and after.
	Refuses once a review from this run is posted. A new finding still waits for a head move, which reopens the run.
	"""
	current = registry.require(run, *AMEND_STATES)
	if not reason.strip():
		raise Refused(RefusalCode.bad_input, "give the reason for the change; it is kept in the audit row")
	if posted := sorted(ledger.posts(current)):
		raise Refused(RefusalCode.bad_state, f"{', '.join(posted)} already has its posted review from this ledger; a posted review is final")
	rows = ledger.recorded(current)
	before = next((r for r in rows if r.finding.id == finding_id), None)
	if before is None:
		raise Refused(RefusalCode.not_found, f"no finding {finding_id} in run {run}'s ledger")
	if changes.get("id", finding_id) != finding_id:
		raise Refused(RefusalCode.bad_input, "an amendment cannot change a finding's id")
	after = _through_gate(current, Finding.model_validate(before.finding.model_dump(mode="json", by_alias=True) | changes), ledger.profile(current))
	result = _merge(current, [after if r.finding.id == finding_id else r for r in rows])
	if isinstance(result, ToolResult):
		return result
	if current.state is not RunState.merged:
		registry.advance(run, RunState.merged)
	n = ledger.amend(current, before, after, result.rows, reason.strip(), current.state)
	return ToolResult(
		ok=True,
		summary=f"{finding_id} amended, {_outcome_summary(after)}; audit row {n}. The run is merged again: call verdict, then draft_review",
		data={"id": finding_id, "outcome": after.outcome, "audit": n, "changed": sorted(changes), "from_state": current.state},
	)


@mcp.tool()
@refusing
def verdict(run: str, claim: dict[str, ClaimStatus], trivial: dict[str, bool] | None = None) -> ToolResult:
	"""Compute the merge verdict per PR and for the pair from the merged ledger. `claim` and `trivial` are keyed by PR
	(`owner/name#n`). A PR missing from `claim` counts as unproven; one missing from `trivial` is not trivial."""
	current = registry.require(run, RunState.merged)
	prs = {_pr_key(p.repo, p.number): p.repo for p in current.prs}
	trivial = trivial or {}
	unknown = sorted((set(claim) | set(trivial)) - set(prs))
	if unknown:
		raise Refused(RefusalCode.bad_input, f"not a PR of run {run}: {', '.join(unknown)}; its PRs are {', '.join(prs)}")
	claims = {key: claim.get(key, ClaimStatus.unproven) for key in prs}
	skipped = {key for key, flag in trivial.items() if flag}
	areas = {name: AreaStatus(s) for name, s in ledger.meta(current, "areas").items()}
	each, pair = per_pr(ledger.merged(current), prs, ledger.profile(current), areas, claims, skipped)
	heads = {repo: shas[-1] for repo, shas in registry.seen_shas(run).items()}
	grading = {
		"claims": claims,
		"trivial": {key: key in skipped for key in prs},
		"heads": heads,
		"prs": {k: v.model_dump() for k, v in each.items()},
		"pair": pair.model_dump(),
	}
	ledger.save_grading(current, grading)
	registry.advance(run, RunState.graded)
	return ToolResult(ok=True, summary=f"pair: {pair.verdict}", data=grading)


@mcp.tool()
@refusing
def draft_review(run: str, repo: str, number: int) -> ToolResult:
	"""Draft one PR's review from the graded ledger: body, inline comments, and the sha256 of the exact payload.
	Refuses when a head moved since grading. A comment whose line is not on the diff moves into the body and is listed."""
	current = registry.require(run, RunState.graded, RunState.drafted, RunState.approved)
	key = _pr_key(repo, number)
	pr = next((p for p in current.prs if _pr_key(p.repo, p.number) == key), None)
	if pr is None:
		raise Refused(RefusalCode.not_found, f"{key} is not a PR of run {run}")
	if key in ledger.posts(current):
		raise Refused(RefusalCode.bad_state, f"{key} already has its posted review; a run posts each PR once")
	grading = ledger.meta(current, "grading")
	gh = github.default()
	now, *_ = runs.head_check(gh, current)
	moved = [f"{_pr_key(p.repo, p.number)} {grading['heads'][p.repo][:12]} -> {p.head_sha[:12]}" for p in now if p.head_sha != grading["heads"][p.repo]]
	if moved:
		raise Refused(RefusalCode.head_moved, f"head moved since grading, run the delta pass: {'; '.join(moved)}")
	head = next(p for p in now if _pr_key(p.repo, p.number) == key)
	result = Verdict.model_validate(grading["prs"][key])
	payload, off_diff = draft.render(
		head,
		[r for r in ledger.merged(current) if repo in r.repos],
		result,
		grading["claims"][key],
		grading["trivial"][key],
		ledger.profile(current),
		gh.pr_files(PrRef(repo=repo, number=number)),
		[k for k in grading["prs"] if k != key],
	)
	draft_id, sha, mark = ledger.save_draft(current, key, payload)
	if current.state is not RunState.approved:  # a paired run stays approved while its other PR waits to post
		registry.advance(run, RunState.drafted)
	if settings.ci():
		cimode.export(registry.get(run))
	return ToolResult(
		ok=True,
		summary=f"draft {draft_id} for {key}: {len(payload['comments'])} inline, {len(off_diff)} moved into the body",
		data={
			"draft": draft_id,
			"payload_sha256": sha,
			"suggested_event": draft.suggested_event(result),
			"commit_id": payload["commit_id"],
			"body": f"{payload['body']}\n\n{mark}",
			"comments": payload["comments"],
			"moved_to_body": off_diff,
		},
	)
