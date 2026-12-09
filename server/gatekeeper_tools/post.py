"""The checks and the request behind `post_review` (design plan §9.3). The person's approval lives in `tools_post`."""

import json
from typing import Literal

from pydantic import BaseModel

from gatekeeper_tools import draft, ledger, registry, settings
from gatekeeper_tools.github import GitHub
from gatekeeper_tools.ledger import Post, StoredDraft
from gatekeeper_tools.model import PrRef, RefusalCode, Refused, RunState
from gatekeeper_tools.verdict import Verdict

Event = Literal["COMMENT", "REQUEST_CHANGES", "APPROVE"]


class Ready(BaseModel):
	"""A draft that passed every check and now needs only the person's approval."""

	ref: PrRef
	draft: StoredDraft
	event: Event
	head_sha: str

	@property
	def payload(self) -> dict:
		return json.loads(self.draft.payload)

	def request(self) -> str:
		"""The reviews API request: the stored payload, the marker under its body, and the event."""
		payload = self.payload
		return json.dumps({**payload, "body": f"{payload['body']}\n\n{self.draft.marker}", "event": self.event})


def _not_in_ci() -> None:
	if settings.ci():
		raise Refused(RefusalCode.ci_mode, "CI mode never posts. Import this run's artifact on your own machine and post it with /gatekeeper-post.")


def prepare(gh: GitHub, run_id: str, repo: str, number: int, event: Event | None) -> Ready | Post:
	"""The PR's earlier post if it has one, else its latest draft once every check before approval passes."""
	_not_in_ci()
	run = registry.get(run_id)
	key = f"{repo}#{number}"
	if key not in {f"{p.repo}#{p.number}" for p in run.prs}:
		raise Refused(RefusalCode.not_found, f"{key} is not a PR of run {run_id}")
	if earlier := ledger.posts(run).get(key):
		return earlier
	if run.state not in (RunState.drafted, RunState.approved):
		raise Refused(RefusalCode.bad_state, f"run {run_id} is {run.state}; posting needs drafted or approved")
	stored = ledger.latest_draft(run, key)
	if stored is None:
		raise Refused(RefusalCode.not_found, f"no draft for {key}; call draft_review first")
	if draft.digest(stored.payload) != stored.payload_sha256:
		raise Refused(RefusalCode.hash_mismatch, f"draft {stored.id} no longer matches its sha256; draft it again")
	suggested = draft.suggested_event(Verdict.model_validate(ledger.meta(run, "grading")["prs"][key]))
	event = event or suggested
	if event not in (suggested, "COMMENT"):
		raise Refused(RefusalCode.bad_input, f"the verdict gives {suggested}; post {suggested} or COMMENT, not {event}")
	ref = PrRef(repo=repo, number=number)
	now = gh.pr(ref)
	drafted_on = json.loads(stored.payload)["commit_id"]
	if now.head_sha != drafted_on:
		raise Refused(RefusalCode.head_moved, f"head moved since the draft, run the delta pass: {drafted_on[:12]} -> {now.head_sha[:12]}")
	if event != "COMMENT" and gh.login() == now.author:
		raise Refused(RefusalCode.own_pr, f"GitHub refuses {event} on your own PR; post COMMENT, which keeps the verdict line")
	ready = Ready(ref=ref, draft=stored, event=event, head_sha=now.head_sha)
	landed = next((r for r in gh.reviews(ref) if stored.marker in r.body), None)
	return ready if landed is None else _post(ready, landed.id, landed.url)


def _post(ready: Ready, review_id: int, url: str) -> Post:
	return Post(
		pr=ready.draft.pr,
		draft=ready.draft.id,
		payload_sha256=ready.draft.payload_sha256,
		event=ready.event,
		head_sha=ready.head_sha,
		review_id=review_id,
		url=url,
	)


def record(run_id: str, post: Post) -> None:
	"""Keep the post, and move the run to `posted` once every PR of the run has one."""
	run = registry.get(run_id)
	ledger.save_post(run, post)
	if run.state not in (RunState.drafted, RunState.approved):
		return
	if {f"{p.repo}#{p.number}" for p in run.prs} <= set(ledger.posts(run)):
		if run.state is RunState.drafted:
			registry.advance(run_id, RunState.approved)
		registry.advance(run_id, RunState.posted)


def send(gh: GitHub, run_id: str, ready: Ready) -> Post:
	"""Post an approved draft. The run is `approved` from here until every PR has its post."""
	_not_in_ci()
	if registry.get(run_id).state is RunState.drafted:
		registry.advance(run_id, RunState.approved)
	review = gh.post_review(ready.ref, ready.request())
	done = _post(ready, review.id, review.url)
	record(run_id, done)
	return done
