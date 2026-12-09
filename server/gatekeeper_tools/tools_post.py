"""`post_review`, the one GitHub write. It posts only the exact text the person approved, on the head that was reviewed."""

from typing import Annotated

from mcp.server.elicitation import AcceptedElicitation, ElicitationResult
from mcp.server.mcpserver import Context, Elicit, Resolve
from pydantic import BaseModel, Field, create_model

from gatekeeper_tools import github, post
from gatekeeper_tools.app import mcp, refusing
from gatekeeper_tools.model import RefusalCode, Refused, ToolResult
from gatekeeper_tools.tools_approval import can_ask

PREVIEW_LINES = 12


class Approval(BaseModel):
	approve: bool = Field(description="Post this exact review")
	payload_sha256: str = Field(description="The sha256 of the review you approve, as shown above")


def _form(sha: str) -> type[Approval]:
	"""The approval form with the shown hash filled in, so the answer names what was approved."""
	return create_model(
		"Approval",
		__base__=Approval,
		payload_sha256=(str, Field(default=sha, description=Approval.model_fields["payload_sha256"].description)),
	)


def _prompt(ready: post.Ready) -> str:
	payload = ready.payload
	lines = payload["body"].splitlines()
	preview = "\n".join(lines[:PREVIEW_LINES]) + ("\n[...]" if len(lines) > PREVIEW_LINES else "")
	return "\n".join(
		[
			f"Post this review to {ready.ref.repo}#{ready.ref.number} as your gh login?",
			f"Event: {ready.event}",
			f"Head: {ready.head_sha}",
			f"Inline comments: {len(payload['comments'])}",
			f"Payload sha256: {ready.draft.payload_sha256}",
			"",
			preview,
		]
	)


def ask(run: str, repo: str, number: int, event: post.Event | None, ctx: Context) -> Elicit[Approval] | None:
	"""Ask only when the post could go ahead. Otherwise ask nothing; the tool body refuses with the reason."""
	if not can_ask(ctx):
		return None
	try:
		ready = post.prepare(github.default(), run, repo, number, event)
	except Refused:
		return None
	return Elicit(_prompt(ready), _form(ready.draft.payload_sha256)) if isinstance(ready, post.Ready) else None


@mcp.tool(meta={"anthropic/requiresUserInteraction": True})
@refusing
def post_review(
	run: str,
	repo: str,
	number: int,
	ctx: Context,
	answer: Annotated[ElicitationResult[Approval], Resolve(ask)],
	event: post.Event | None = None,
) -> ToolResult:
	"""Post one PR's latest draft as a review, after the person approves its exact payload in the app.
	`event` defaults to the verdict's; COMMENT is the other choice. A PR that already has its review gets it back."""
	gh = github.default()
	# Checked again after the answer: on older protocols the person answers mid-call, and the head can move meanwhile.
	ready = post.prepare(gh, run, repo, number, event)
	if isinstance(ready, post.Post):
		post.record(run, ready)
		return ToolResult(ok=True, summary=f"already posted: {ready.url}", data={**ready.model_dump(), "already_posted": True})
	if not can_ask(ctx):
		raise Refused(RefusalCode.no_elicitation, "This client cannot ask the person, so nothing is posted.")
	if not isinstance(answer, AcceptedElicitation):
		code = RefusalCode.declined if answer.action == "decline" else RefusalCode.cancelled
		raise Refused(code, f"The person chose {answer.action}; nothing is posted.")
	if not isinstance(answer.data, Approval) or not answer.data.approve:
		raise Refused(RefusalCode.not_confirmed, "The person did not approve this review; nothing is posted.")
	if answer.data.payload_sha256 != ready.draft.payload_sha256:
		reason = f"the approval names {answer.data.payload_sha256[:12]}, the draft is {ready.draft.payload_sha256[:12]}; nothing is posted"
		raise Refused(RefusalCode.approval_mismatch, reason)
	done = post.send(gh, run, ready)
	return ToolResult(ok=True, summary=f"posted {done.event} on {done.pr}: {done.url}", data={**done.model_dump(), "already_posted": False})
