"""Keeping a profile current: `setup_drift` reports what changed in a repo since setup, and `setup_learn` offers what past
reviews taught, one proposal at a time, for the person to approve."""

from pathlib import Path
from typing import Annotated, Literal

from mcp.server.elicitation import AcceptedElicitation, ElicitationResult
from mcp.server.mcpserver import Context, Elicit, Resolve
from pydantic import BaseModel, Field, create_model

from gatekeeper_tools import config, drift, learn
from gatekeeper_tools.app import mcp, refusing
from gatekeeper_tools.model import RefusalCode, Refused, ToolResult
from gatekeeper_tools.tools_approval import can_ask
from gatekeeper_tools.tools_setup import _checkout, _login, _scan, _slug

Decision = Literal["approve", "reject", "later"]


@mcp.tool()
@refusing
def setup_drift(workspace: str, repo: str) -> ToolResult:
	"""Scan the repo again and compare it, field by field, with what setup saw when the person last confirmed the profile.
	Read-only. Each change carries its old and new value, where the scan read it, and a level: info, warn or block.
	Fix drift with `setup_propose` and `update`."""
	slug = _slug(repo, workspace)
	clone = drift.clone_of(workspace, slug)
	root = drift.locate(workspace, slug, clone)
	lock = drift.read_lock(root)
	result, _ = _scan(_checkout(str(clone)), slug)
	found = drift.diff(lock, result, root / "setup.lock.json")
	counts = {lvl: sum(c.level == lvl for c in found.changes) for lvl in drift.LEVELS}
	summary = f"{len(found.changes)} field(s) drifted: " + ", ".join(f"{n} {lvl}" for lvl, n in counts.items() if n) if found.changes else "no drift"
	if not found.baseline:
		summary += ". The lock has no scan fingerprint yet; an update records one"
	return ToolResult(ok=True, summary=summary, data={"clone": str(clone), **found.model_dump(mode="json")})


def _learning(workspace: str, repo: str) -> tuple[str, Path, list[learn.Proposal]]:
	slug = _slug(repo, workspace)
	clone = drift.clone_of(workspace, slug)
	root = drift.locate(workspace, slug, clone)
	profile = config.load_repo(workspace, slug, clone, drift.external(workspace))
	return slug, root, learn.pending(workspace, slug, root, profile.config)


class LearnForm(BaseModel):
	decision: Decision = Field("later", description="approve saves it; reject never asks again; later asks again when it has more evidence")


def ask_learn(workspace: str, repo: str, ctx: Context) -> Elicit[BaseModel] | None:
	if not can_ask(ctx):
		return None
	try:
		_, _, pending = _learning(workspace, repo)
	except Refused:
		return None
	if not pending:
		return None
	p = pending[0]
	form = create_model("Answer", __base__=LearnForm, proposal=(str, Field(default=p.id, description="Proposal ID, as shown")))
	return Elicit(_text(p), form)


def _text(p: learn.Proposal) -> str:
	return "\n".join([f"{p.id}: {p.text}", "", "Evidence:", *(f"- {e}" for e in p.evidence[:8])])


@mcp.tool(meta={"anthropic/requiresUserInteraction": True})
@refusing
def setup_learn(
	workspace: str,
	repo: str,
	ctx: Context,
	answer: Annotated[ElicitationResult[BaseModel], Resolve(ask_learn)],
	proposal: str | None = None,
	decision: Decision | None = None,
) -> ToolResult:
	"""Offer one thing past reviews of the repo taught, with its evidence, for the person to approve, reject, or leave for
	later. Nothing is saved without their approval. An approved suppression expires after 90 days. Call again for the next.

	Only when the client cannot ask the person: show `proposal.text` and its evidence from the last result, then pass the
	person's own reply as `proposal` (its ID) and `decision`. Never decide for them."""
	slug, root, pending = _learning(workspace, repo)
	active = [s.model_dump(mode="json") for s in learn.suppressions(root) if s.expires >= learn.today()]
	if not pending:
		return ToolResult(ok=True, summary="nothing to learn from past reviews", data={"pending": 0, "active": active})
	asking = can_ask(ctx)
	if asking and (proposal or decision):
		raise Refused(RefusalCode.bad_input, "This client can ask the person, so the decision comes from the app's form, not from tool arguments.")
	if asking:
		if not isinstance(answer, AcceptedElicitation) or answer.data is None:
			code = RefusalCode.declined if getattr(answer, "action", "") == "decline" else RefusalCode.cancelled
			raise Refused(code, f"The person chose {getattr(answer, 'action', 'cancel')}. Nothing was saved.")
		data = answer.data.model_dump()
		if data["proposal"] != pending[0].id:
			raise Refused(RefusalCode.approval_mismatch, f"the answer is for {data['proposal']}, and {pending[0].id} is next. Call again.")
		chosen, decision, via = pending[0], data["decision"], "elicitation"
	elif decision is None:
		return ToolResult(
			ok=True,
			summary=f"{len(pending)} proposal(s). Show the person this one, then pass their reply as proposal and decision",
			data={"next": "decide", "proposal": pending[0].model_dump(), "pending": len(pending), "active": active},
		)
	else:
		chosen = next((p for p in pending if p.id == proposal), None)
		if chosen is None:
			raise Refused(RefusalCode.bad_input, f"{proposal} is not pending. Pending: {[p.id for p in pending]}")
		via = "chat"
	result = learn.decide(workspace, slug, root, chosen, decision, _login(), via)
	return ToolResult(
		ok=True,
		summary=f"{chosen.id}: {decision}",
		data={"decided": chosen.id, "decision": decision, "via": via, "pending": len(pending) - 1, **result},
	)
