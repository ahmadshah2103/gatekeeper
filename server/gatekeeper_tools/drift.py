"""Setup drift: what a fresh scan of a repo sees that differs from what setup saw when the person last confirmed it.

The lock keeps the scan's value for every field (`SetupLock.seen`). `diff` compares a new scan with it field by field, so
a value the person corrected at setup is not drift; only a change in the repo is. Each change gets a level:

- block: the app set, an app's adapter or entry, or a framework changed. The adapter may no longer apply.
- info: tool and UX facts. They tune reviews and never make one wrong.
- warn: everything else, such as build, migrate and CI commands, checks, actors, gates and sensitive paths.

An update (`setup_propose` with `update`) asks the person about the changes only, then patches the written profile.
"""

import json
import re
import tempfile
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel

from gatekeeper_tools import config, propose
from gatekeeper_tools.model import RefusalCode, Refused
from gatekeeper_tools.scan.facts import ScanResult, Status

Level = Literal["info", "warn", "block"]
LEVELS: tuple[Level, ...] = ("info", "warn", "block")
BLOCK = re.compile(r"^apps(\.[^.]+\.(adapters|entry))?$")
FRAMEWORKS = re.compile(r"^apps\.[^.]+\.frameworks$")
INFO = re.compile(r"^(tools|apps\.[^.]+\.ux)\.")


class Change(BaseModel):
	field: str
	kind: Literal["added", "changed", "removed"]
	level: Level
	was: Any = None
	now: Any = None
	status: Status | None = None  # the new scan's status; None when the scan no longer has the field
	evidence: list[str] = []  # where the new scan read it


class Drift(BaseModel):
	repo: str
	lock: str
	baseline: bool  # False: the lock predates drift checks, so every scanned value shows as added
	head: dict[str, str | None]
	level: Level | None
	changes: list[Change]
	unjudged: list[str]  # scanners that failed this time: their fields are not reported as removed


def _machine(workspace: str) -> dict:
	path = config.machine_path(workspace)
	return (yaml.safe_load(path.read_text()) or {}) if path.is_file() else {}


def external(workspace: str) -> bool:
	return bool(_machine(workspace).get("external_profiles"))


def locate(workspace: str, slug: str, clone: Path) -> Path:
	"""The repo's profile folder, in the clone or under the person's config when the workspace keeps profiles outside."""
	return config.profile_root(workspace, slug, clone, external(workspace))


def clone_of(workspace: str, slug: str) -> Path:
	repos = _machine(workspace).get("repos") or {}
	if slug not in repos:
		raise Refused(RefusalCode.not_configured, f"{config.machine_path(workspace)} maps no clone for {slug}. Run /gatekeeper-setup.")
	return Path(repos[slug]).expanduser()


def read_lock(root: Path) -> config.SetupLock:
	path = root / "setup.lock.json"
	if not path.is_file():
		raise Refused(RefusalCode.not_configured, f"no {path}: nothing to compare with. Run /gatekeeper-setup.")
	return config._parse(config.SetupLock, json.loads(path.read_text()), path)


def diff(lock: config.SetupLock, scan: ScanResult, lock_path: Path) -> Drift:
	now = propose.seen_of(scan)
	changes: list[Change] = []
	for field in sorted(set(lock.seen) | set(now)):
		was, new = lock.seen.get(field), now.get(field)
		if _same(was, new) or (new is None and scan.errors):
			continue
		fact = scan.get(field)
		kind = "added" if was is None else "removed" if new is None else "changed"
		changes.append(
			Change(
				field=field,
				kind=kind,
				level=level(field, was, new),
				was=was,
				now=new,
				status=fact.status if fact else None,
				evidence=[propose._evidence(e) for e in fact.evidence] if fact else [],
			)
		)
	top = max((LEVELS.index(c.level) for c in changes), default=None)
	return Drift(
		repo=scan.repo,
		lock=str(lock_path),
		baseline=bool(lock.seen),
		head={"locked": lock.fingerprint.get("head"), "now": scan.head},
		level=None if top is None else LEVELS[top],
		changes=changes,
		unjudged=[f"{e.scanner}: {e.reason}" for e in scan.errors],
	)


def level(field: str, was: Any, now: Any) -> Level:
	if BLOCK.match(field):
		return "block"
	if FRAMEWORKS.match(field):
		return "block" if _names(was) != _names(now) else "warn"
	return "info" if INFO.match(field) else "warn"


def _names(frameworks: Any) -> set[str]:
	return {f.get("name") for f in frameworks if isinstance(f, dict)} if isinstance(frameworks, list) else set()


def _same(a: Any, b: Any) -> bool:
	return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def update_state(drift: Drift, scan: ScanResult, workspace: str, path: str) -> propose.State:
	"""An interview over the drifted fields only. A changed value goes on the confirm screen, showing what it was. A field
	the scan can no longer answer becomes a question. Skipping one keeps what the profile has."""
	items: list[propose.Item] = []
	for change in drift.changes:
		fact = scan.get(change.field)
		reads = propose.reads_config(change.field)
		was = f"Changed since setup. Was: {propose.render(change.was) or 'nothing'}"
		item = propose.Item(
			field=change.field,
			scanned=fact.status if fact else Status.ask,
			ask=change.now is None,
			config=reads,
			value=change.now,
			evidence=fact.evidence if fact else [],
			question=(fact.question if fact else None) or f"The scan no longer finds {change.field}. What is it now? Skip keeps the profile's value.",
			candidates=(fact.candidates if fact and fact.candidates else [change.was] if change.was is not None else []),
			note=was,
		)
		if item.ask and not reads:
			item.decision = propose.Decision.skipped
		items.append(item)
	return propose.State(workspace=workspace, repo=scan.repo, path=path, head=scan.head, mode="update", items=items, seen=propose.seen_of(scan))


def write_update(state: propose.State, where: propose.Target, login: str | None, via: str) -> dict:
	"""Patch the written profile with the settled changes and refresh the lock. Fields the loader rejects are asked again."""
	cfg_path = where.root / "config.yml"
	current = config._read_yaml(cfg_path)
	lock = read_lock(where.root)
	default = str(where.root / "profile" / propose.SENSITIVE) if where.external else f".gatekeeper/profile/{propose.SENSITIVE}"
	sensitive_path = current.get("sensitive_file") or default
	part, sensitive, derived, problems = propose.compose(state, sensitive_path)
	cfg = merge(current, part)
	problems = {**propose.problems_of(cfg), **problems}
	if problems:
		return {"reopened": propose.reopen_for(state, problems)}
	fresh = propose.lock_of(state, derived, login)
	new_lock = {**fresh, "fields": {**lock.model_dump(mode="json", exclude_none=True)["fields"], **fresh["fields"]}}
	files = {"config.yml": yaml.safe_dump(cfg, sort_keys=False), "setup.lock.json": json.dumps(new_lock, indent=1) + "\n"}
	if sensitive:
		sensitive_file = where.root / "profile" / propose.SENSITIVE
		old = (yaml.safe_load(sensitive_file.read_text()) or {}) if sensitive_file.is_file() else {}
		files[f"profile/{propose.SENSITIVE}"] = yaml.safe_dump({**old, **sensitive}, sort_keys=False)
	with tempfile.TemporaryDirectory() as tmp:
		for rel, text in files.items():
			propose._write(Path(tmp) / ".gatekeeper" / rel, text)
		config.load_repo(state.workspace, state.repo, Path(tmp), external=False)
	written = [str(propose._write(where.root / rel, text)) for rel, text in files.items()]
	state.written = str(cfg_path)
	propose._log(state, "write", via, written)
	settled = [i.field for i in state.items if i.decision in propose.SETTLED]
	kept = [i.field for i in state.items if i.decision is propose.Decision.skipped]
	return {"written": written, "updated": settled, "kept": kept, "derived": derived, "gaps": []}


def merge(base: Any, part: Any) -> Any:
	"""`part` over `base`: mappings merge key by key, and any other value, lists included, replaces what was there."""
	if isinstance(base, dict) and isinstance(part, dict):
		return {**base, **{key: merge(base.get(key), value) for key, value in part.items()}}
	return part
