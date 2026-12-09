"""CI mode: a run in CI drafts but never posts. Its briefing and drafts go to an artifact folder, which a person imports
on their own machine, where `post_review` posts each draft after its head re-check and their approval.

One run's artifact, `<ci_out>/<run>/`:

    manifest.json      what the import trusts: run, workspace, PR heads, and each PR's draft id and sha256
    ledger.sqlite      the run's ledger, with the exact draft text each sha256 is taken of
    briefing.md        the briefing, when the review wrote one, with secret-shaped strings hidden
    drafts/<pr>.md     each draft as it would post, for people reading the artifact or the check summary
"""

import json
import os
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, StringConstraints, model_validator

from gatekeeper_tools import __version__, draft, ledger, registry, secrets, settings
from gatekeeper_tools.model import PrState, RefusalCode, Refused, Run, RunId, RunState
from gatekeeper_tools.verdict import Verdict

MANIFEST = "manifest.json"
BRIEFING = "briefing.md"


class Actions(BaseModel):
	"""The GitHub Actions run that made the artifact, from its environment. Empty outside Actions."""

	repository: str = ""
	run_id: Annotated[str, StringConstraints(pattern=r"^[0-9]*$")] = ""
	run_attempt: str = ""
	server_url: str = ""


class DraftEntry(BaseModel):
	draft: str
	payload_sha256: str
	suggested_event: str
	file: str


class Manifest(BaseModel):
	format: Literal[1]
	run: RunId
	workspace: str
	state: RunState
	prs: list[PrState]
	drafts: dict[str, DraftEntry]
	server_version: str
	exported_at: datetime
	actions: Actions = Actions()

	@model_validator(mode="after")
	def _drafts_are_prs_of_the_run(self):
		unknown = set(self.drafts) - {f"{p.repo}#{p.number}" for p in self.prs}
		if unknown:
			raise ValueError(f"drafts for PRs the run does not hold: {sorted(unknown)}")
		return self


def _file(key: str) -> str:
	return key.replace("/", "__").replace("#", "-") + ".md"


def _readable(key: str, stored: ledger.StoredDraft, event: str) -> str:
	payload = json.loads(stored.payload)
	lines = [f"# Draft {stored.id} for {key}", "", f"Suggested event: {event}. Head: `{payload['commit_id']}`.", f"Payload sha256: `{stored.payload_sha256}`."]
	lines += ["", "## Body", "", payload["body"]]
	if payload["comments"]:
		lines += ["", "## Inline comments"]
		for c in payload["comments"]:
			where = f"{c['path']}:{c['start_line']}-{c['line']}" if "start_line" in c else f"{c['path']}:{c['line']}"
			lines += ["", f"### `{where}`", "", c["body"]]
	return "\n".join(lines) + "\n"


def export(run: Run) -> Path:
	"""Write or refresh one run's artifact folder. The manifest goes last, so a half-written folder does not import."""
	out = settings.ci_out() / run.id
	(out / "drafts").mkdir(parents=True, exist_ok=True)
	(out / MANIFEST).unlink(missing_ok=True)
	with closing(sqlite3.connect(run.folder / "ledger.sqlite")) as src, closing(sqlite3.connect(out / "ledger.sqlite")) as dst:
		src.backup(dst)
	if (run.folder / BRIEFING).is_file():
		(out / BRIEFING).write_text(secrets.redact((run.folder / BRIEFING).read_text(), []))
	grading = ledger.meta(run, "grading") or {"prs": {}}
	drafts = {}
	for pr in run.prs:
		key = f"{pr.repo}#{pr.number}"
		stored = ledger.latest_draft(run, key)
		if stored is None:
			continue
		event = draft.suggested_event(Verdict.model_validate(grading["prs"][key]))
		(out / "drafts" / _file(key)).write_text(_readable(key, stored, event))
		drafts[key] = DraftEntry(draft=stored.id, payload_sha256=stored.payload_sha256, suggested_event=event, file=f"drafts/{_file(key)}")
	actions = Actions(**{field: os.environ.get(f"GITHUB_{field.upper()}", "") for field in Actions.model_fields})
	manifest = Manifest(
		format=1, run=run.id, workspace=run.workspace, state=run.state, prs=run.prs, drafts=drafts,
		server_version=__version__, exported_at=datetime.now(UTC), actions=actions,
	)
	(out / MANIFEST).write_text(manifest.model_dump_json(indent=1))
	return out


def _find(source: Path) -> Path:
	"""The artifact folder: `source` itself, or its one subfolder with a manifest (as `gh run download` unpacks it)."""
	if (source / MANIFEST).is_file():
		return source
	found = sorted(p.parent for p in source.glob(f"*/{MANIFEST}"))
	if len(found) != 1:
		names = ", ".join(p.name for p in found) or "none"
		raise Refused(RefusalCode.not_found, f"{source} needs exactly one run with a {MANIFEST}; found {names}. Pass the run's own folder.")
	return found[0]


def local_id(manifest: Manifest) -> str:
	"""The imported run's ID here. It names the Actions run, so two CI runs of one PR import side by side."""
	return f"ci{manifest.actions.run_id}-{manifest.run}"


def _check(run: Run, manifest: Manifest) -> None:
	"""Each draft the manifest names is the latest in the ledger, still matches its sha256, and has its verdict."""
	grading = ledger.meta(run, "grading") or {"prs": {}}
	for key, entry in manifest.drafts.items():
		stored = ledger.latest_draft(run, key)
		if stored is None or (stored.id, stored.payload_sha256) != (entry.draft, entry.payload_sha256):
			raise Refused(RefusalCode.hash_mismatch, f"the ledger's draft for {key} is not the one the manifest names ({entry.draft})")
		if draft.digest(stored.payload) != stored.payload_sha256:
			raise Refused(RefusalCode.hash_mismatch, f"draft {stored.id} for {key} no longer matches its sha256")
		if key not in grading["prs"]:
			raise Refused(RefusalCode.not_found, f"the ledger has no verdict for {key}")


def import_run(source: Path) -> tuple[Run, bool]:
	"""Register a CI run's artifact as a drafted run here. Returns the run and whether this call imported it.
	Importing the same artifact again returns the run as it is, posted or not."""
	folder = _find(source)
	raw = (folder / MANIFEST).read_text()
	manifest = Manifest.model_validate_json(raw)
	if not manifest.drafts:
		raise Refused(RefusalCode.not_found, f"run {manifest.run}'s artifact holds no drafts, so there is nothing to post")
	run_id = local_id(manifest)
	try:
		existing = registry.get(run_id)
	except Refused:
		existing = None
	if existing is not None:
		if (existing.folder / MANIFEST).read_text() != raw:
			raise Refused(RefusalCode.bad_state, f"run {run_id} was imported from a different artifact; tear it down first")
		return existing, False
	dest = settings.runs_root() / run_id
	if dest.exists():
		raise Refused(RefusalCode.bad_state, f"{dest} exists but no run {run_id} is registered; move it aside")
	run = Run(id=run_id, workspace=manifest.workspace, prs=manifest.prs, state=RunState.drafted, port_block=registry.IMPORTED, folder=dest,
		created_at=datetime.now(UTC))
	shutil.copytree(folder, dest)
	try:
		_check(run, manifest)
		return registry.adopt(run), True
	except BaseException:
		shutil.rmtree(dest, ignore_errors=True)
		raise
