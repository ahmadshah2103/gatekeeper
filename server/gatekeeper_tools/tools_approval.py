"""Asking the person to approve an exact payload. `post_review` (P2-4) builds on this."""

import hashlib
from typing import Annotated

from mcp.server.elicitation import AcceptedElicitation, ElicitationResult
from mcp.server.mcpserver import Context, Elicit, Resolve
from pydantic import BaseModel, Field

from gatekeeper_tools.app import mcp
from gatekeeper_tools.model import Refusal, RefusalCode, ToolResult


class Confirm(BaseModel):
	approve: bool = Field(description="Approve this exact payload")


def can_ask(ctx: Context) -> bool:
	caps = ctx.client_capabilities
	return caps is not None and caps.elicitation is not None


def digest_of(payload: str) -> str:
	return hashlib.sha256(payload.encode()).hexdigest()


def ask_approval(payload: str, ctx: Context) -> Elicit[Confirm] | Confirm:
	if not can_ask(ctx):
		return Confirm(approve=False)
	preview = payload if len(payload) <= 400 else payload[:400] + " [cut]"
	return Elicit(f"Approve this payload?\nsha256 {digest_of(payload)[:12]}\n\n{preview}", Confirm)


@mcp.tool(meta={"anthropic/requiresUserInteraction": True})
def approve_probe(
	payload: str,
	ctx: Context,
	answer: Annotated[ElicitationResult[Confirm], Resolve(ask_approval)],
) -> ToolResult:
	"""Ask the person to approve a payload. Approves only on an explicit yes."""
	digest = digest_of(payload)

	def refuse(code: RefusalCode, reason: str) -> ToolResult:
		return ToolResult(ok=False, summary=reason, data={"payload_sha256": digest}, refusal=Refusal(code=code, reason=reason))

	if not can_ask(ctx):
		return refuse(RefusalCode.no_elicitation, "This client cannot ask the person, so nothing is approved.")
	if not isinstance(answer, AcceptedElicitation):
		code = RefusalCode.declined if answer.action == "decline" else RefusalCode.cancelled
		return refuse(code, f"The person chose {answer.action}.")
	if not answer.data.approve:
		return refuse(RefusalCode.not_confirmed, "The person submitted the form without ticking approve.")
	return ToolResult(ok=True, summary="approved", data={"payload_sha256": digest})
