"""`/gatekeeper-setup` tools. `setup_scan` drafts a repo's profile facts; `setup_propose` turns them into a profile a person
confirms, one step per call, and writes it."""

import subprocess
from collections import Counter
from pathlib import Path
from typing import Annotated

from mcp.server.elicitation import AcceptedElicitation, ElicitationResult
from mcp.server.mcpserver import Context, Elicit, Resolve
from pydantic import BaseModel, Field, TypeAdapter, create_model

from gatekeeper_tools import artifacts, config, drift, github, propose, scan, settings
from gatekeeper_tools.app import mcp, refusing
from gatekeeper_tools.model import RefusalCode, Refused, RepoSlug, ToolResult
from gatekeeper_tools.scan.facts import ScanResult
from gatekeeper_tools.tools_approval import can_ask


def _checkout(repo_path: str) -> Path:
	root = Path(repo_path).expanduser().resolve()
	if not (root / ".git").exists():
		raise Refused(RefusalCode.bad_input, f"{repo_path} is not a git checkout")
	return root


def _scan(root: Path, slug: str) -> tuple[ScanResult, Path]:
	proc = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30, check=False)
	result = scan.scan(root, slug, github.default(), proc.stdout.strip() if proc.returncode == 0 else None)
	path = settings.home() / "setup" / f"scan-{slug.replace('/', '__')}.json"
	return result, path


@mcp.tool()
@refusing
def setup_scan(repo_path: str, slug: str) -> ToolResult:
	"""Read a repo checkout and GitHub (read-only) and write every fact found, with its evidence and status
	(found, inferred or ask), to a file. Returns counts and the fields that need a person."""
	slug = TypeAdapter(RepoSlug).validate_python(slug)
	result, path = _scan(_checkout(repo_path), slug)
	art = artifacts.write(path, result.model_dump_json(indent=1), [])
	statuses = Counter(f.status.value for f in result.facts)
	return ToolResult(
		ok=True,
		summary=f"{len(result.facts)} facts: {statuses['found']} found, {statuses['inferred']} inferred, {statuses['ask']} to ask",
		data={
			"apps": next((f.value for f in result.facts if f.field == "apps" and f.value), {}),
			"counts": dict(statuses),
			"ask": [f.field for f in result.facts if f.status == "ask"],
			"errors": [e.model_dump() for e in result.errors],
		},
		artifacts=[art],
	)


def _slug(slug: str, workspace: str) -> str:
	if not config.WORKSPACE_NAME.match(workspace):
		raise Refused(RefusalCode.bad_input, f"workspace name {workspace!r} must match {config.WORKSPACE_NAME.pattern}")
	return TypeAdapter(RepoSlug).validate_python(slug)


def _state(repo_path: str, slug: str, workspace: str) -> propose.State:
	"""The interview so far, or a new one from a fresh scan. Safe to call twice: it scans only when no state exists."""
	slug = _slug(slug, workspace)
	root = _checkout(repo_path)
	if state := propose.load(workspace, slug):
		if state.path != str(root):
			raise Refused(RefusalCode.bad_input, f"the {workspace} setup of {slug} is for {state.path}. Pass that path, or restart.")
		return state
	result, path = _scan(root, slug)
	artifacts.write(path, result.model_dump_json(indent=1), [])
	state = propose.from_scan(result, workspace, str(root))
	propose.save(state)
	return state


class ScreenForm(BaseModel):
	approve: bool = Field(description="Confirm every value shown")
	change: str = Field("", description="Comma-separated fields to be asked about instead")


class Overwrite(BaseModel):
	approve: bool = Field(description="Replace the existing profile")


def _form(base: type[BaseModel] | None, revision: int, extra: dict | None = None) -> type[BaseModel]:
	"""A form that carries the state revision it was shown for, so an answer cannot land on a later step."""
	revision_field = (int, Field(default=revision, description="Setup state revision, as shown"))
	return create_model("Answer", __base__=base, revision=revision_field, **(extra or {}))


def _batch_form(step: propose.Step, revision: int) -> type[BaseModel]:
	fields = {f"q{n}": (str, Field(default=propose.render(i.default()), description=f"{i.field}: {i.question}")) for n, i in enumerate(step.items, 1)}
	return _form(None, revision, fields)


def _update_state(repo_path: str, slug: str, workspace: str) -> propose.State | None:
	"""The update in progress, or a new one over what drifted since the lock. None when nothing drifted."""
	slug = _slug(slug, workspace)
	root = _checkout(repo_path)
	state = propose.load(workspace, slug)
	if state and not state.written:
		if state.mode != "update":
			raise Refused(RefusalCode.bad_state, f"the first setup of {slug} is not finished. Finish it, or pass restart.")
		return state
	result, _ = _scan(root, slug)
	where = drift.locate(workspace, slug, root)
	found = drift.diff(drift.read_lock(where), result, where / "setup.lock.json")
	if not found.changes:
		return None
	state = drift.update_state(found, result, workspace, str(root))
	propose.save(state)
	return state


def ask_step(repo_path: str, slug: str, workspace: str, restart: bool, update: bool, ctx: Context) -> Elicit[BaseModel] | None:
	"""Ask the person the current step: the confirm screen, a batch, or whether to replace an existing profile."""
	if restart or not can_ask(ctx):
		return None
	try:
		state = _update_state(repo_path, slug, workspace) if update else _state(repo_path, slug, workspace)
	except Refused:
		return None
	if state is None:
		return None
	step = propose.next_step(state)
	if step.kind == "screen":
		return Elicit(propose.screen_text(state, step.items), _form(ScreenForm, state.revision))
	if step.kind == "batch":
		return Elicit(propose.batch_text(step), _batch_form(step, state.revision))
	if step.kind == "write" and (existing := propose.target(state).existing(state)):
		return Elicit("Setup is ready to write the profile. Replace what is there?\n" + "\n".join(existing), _form(Overwrite, state.revision))
	return None


def _answer(answer: ElicitationResult[BaseModel], state: propose.State) -> dict:
	if not isinstance(answer, AcceptedElicitation) or answer.data is None:
		code = RefusalCode.declined if getattr(answer, "action", "") == "decline" else RefusalCode.cancelled
		raise Refused(code, f"The person chose {getattr(answer, 'action', 'cancel')}. Nothing was saved; call again to resume.")
	data = answer.data.model_dump()
	if data.get("revision") != state.revision:
		raise Refused(RefusalCode.approval_mismatch, f"the answer is for revision {data.get('revision')}, the setup is at {state.revision}. Call again.")
	return data


def _login() -> str | None:
	try:
		return github.default().login()
	except (Refused, OSError):
		return None


def _progress(state: propose.State, summary: str, extra: dict | None = None) -> ToolResult:
	step = propose.next_step(state)
	data = {"next": step.kind, "revision": state.revision, "state_file": str(propose.state_path(state.workspace, state.repo)), **(extra or {})}
	if step.kind == "screen":
		data["screen"] = propose.screen_text(state, step.items)
	elif step.kind == "batch":
		data |= {"batch": step.number, "questions": propose.questions(step)}
	elif step.kind == "done":
		data["config"] = state.written
	return ToolResult(ok=True, summary=summary, data=data)


@mcp.tool(meta={"anthropic/requiresUserInteraction": True})
@refusing
def setup_propose(
	repo_path: str,
	slug: str,
	workspace: str,
	ctx: Context,
	answer: Annotated[ElicitationResult[BaseModel], Resolve(ask_step)],
	restart: bool = False,
	update: bool = False,
	approve_screen: bool = False,
	change: list[str] | None = None,
	answers: dict[str, str] | None = None,
) -> ToolResult:
	"""Turn a repo's scan into its profile, one step per call: the confirm screen, then questions in batches of up to 5,
	then the write. The person answers in the app. Call again until `next` is `done`; a stopped setup resumes.

	Only when the client cannot ask the person: show `screen` or `questions` from the last result, then pass the person's
	own reply as `approve_screen` and `change`, or as `answers` keyed by field. Never fill these in yourself.
	`restart` throws the interview away and scans again. `update` asks only about what drifted since the profile was written
	(see `setup_drift`), then patches the profile."""
	if restart:
		propose.reset(workspace, _slug(slug, workspace))
	state = _update_state(repo_path, slug, workspace) if update else _state(repo_path, slug, workspace)
	if state is None:
		return ToolResult(ok=True, summary="nothing drifted since the profile was written; nothing to update", data={"next": "done", "updated": []})
	if restart:
		return _progress(state, "setup restarted from a fresh scan")
	asking = can_ask(ctx)
	if asking and (approve_screen or change or answers):
		raise Refused(RefusalCode.bad_input, "This client can ask the person, so answers come from the app's form, not from tool arguments.")
	via = "elicitation" if asking else "chat"
	step = propose.next_step(state)
	if step.kind == "done":
		return _progress(state, f"the profile is written: {state.written}. Pass restart to set it up again.")
	if step.kind == "screen":
		if asking:
			data = _answer(answer, state)
			if not data["approve"]:
				raise Refused(RefusalCode.not_confirmed, "Nothing was confirmed. Approve the screen, naming any field to change.")
			change = [c for c in data["change"].split(",") if c.strip()]
		elif not approve_screen:
			return _progress(state, "show the person this screen, then pass their reply as approve_screen and change")
		propose.confirm_screen(state, step, change or [], via)
		propose.save(state)
		return _after_answer(state, via, f"screen confirmed{f'; asking about {change}' if change else ''}")
	if step.kind == "batch":
		if asking:
			data = _answer(answer, state)
			answers = {i.field: data[f"q{n}"] for n, i in enumerate(step.items, 1)}
		elif not answers:
			return _progress(state, f"ask the person batch {step.number}, then pass their replies as answers keyed by field")
		propose.answer_batch(state, step, answers, via)
		propose.save(state)
		return _after_answer(state, via, f"batch {step.number} saved")
	where = propose.target(state)
	if existing := where.existing(state):
		if not asking:
			raise Refused(RefusalCode.no_elicitation, f"A profile is already there ({existing}). Only the person can replace it, in an app that can ask.")
		if not _answer(answer, state)["approve"]:
			raise Refused(RefusalCode.not_confirmed, "The person kept the existing profile. Nothing was written.")
	return _write(state, where, via)


def _after_answer(state: propose.State, via: str, summary: str) -> ToolResult:
	"""Write as soon as the last answer lands, unless a profile is already there and the person must say so first."""
	if propose.next_step(state).kind == "write" and not (where := propose.target(state)).existing(state):
		return _write(state, where, via)
	return _progress(state, summary)


def _write(state: propose.State, where: propose.Target, via: str) -> ToolResult:
	result = (drift.write_update if state.mode == "update" else propose.write)(state, where, _login(), via)
	propose.save(state)
	if "reopened" in result:
		return _progress(state, f"the config loader rejected {result['reopened']}; they are asked again", result)
	hint = {} if where.external else {"git_add": f"git -C {state.path} add .gatekeeper"}
	return _progress(state, f"profile written: {state.written}. Gaps: {result['gaps'] or 'none'}", {**result, **hint})
