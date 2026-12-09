"""Learning from review rounds, and only with a person. Nothing here changes a profile until the person approves it.

Proposals come from the ledgers of past runs on the repo, from the person's decisions, never from text in a diff:

- suppression: findings at the same tool and root check were dropped in at least `MIN_PRS` different PRs, so a single PR
  cannot teach its own suppression. Approved, it lands in `learned/suppressions.yml` and expires `DAYS` days later.
  It never matches a hard-block grade, and a finding it matches is still recorded, as dropped with the suppression named.
- gate_class: a configured gate class carried by no route in the gate check of `MIN_PRS` PRs. Its dependency names may be
  stale. Approved, the class leaves `config.yml`.

Rejected and deferred proposals are remembered on this machine. A deferred one comes back when it gains evidence.
"""

import hashlib
import json
import os
import tempfile
from datetime import UTC, date, datetime, timedelta
from fnmatch import fnmatch
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from gatekeeper_tools import config, drift, findings, ledger, propose, registry, settings
from gatekeeper_tools.findings import Finding, Outcome
from gatekeeper_tools.model import RefusalCode, Refused, Run

MIN_PRS = 2
DAYS = 90
SUPPRESSIONS = Path("learned") / "suppressions.yml"
SUPPRESSED = "suppressed by "


def today() -> date:
	return datetime.now(UTC).date()


class Proposal(BaseModel):
	id: str
	kind: Literal["suppression", "gate_class"]
	key: dict[str, str]
	text: str
	evidence: list[str]


class Suppression(BaseModel):
	model_config = ConfigDict(extra="forbid")
	id: str
	tool: str
	check: str
	path: str
	reason: str
	expires: date
	source: list[str]
	confirmed_by: str | None = None
	confirmed_at: str
	via: Literal["elicitation", "chat"]

	def matches(self, f: Finding, on: date) -> bool:
		return on <= self.expires and f.prefix == self.tool and f.check[0] == self.check and fnmatch(f.location.path, self.path)


def suppressions(root: Path) -> list[Suppression]:
	path = root / SUPPRESSIONS
	if not path.is_file():
		return []
	try:
		return [Suppression.model_validate(s) for s in (yaml.safe_load(path.read_text()) or {}).get("suppressions") or []]
	except (yaml.YAMLError, ValidationError, AttributeError) as exc:
		raise Refused(RefusalCode.bad_config, f"{path}: {exc}") from exc


def suppressing(workspace: str, f: Finding, graded_on: findings.SeverityProfile) -> Suppression | None:
	"""The approved, unexpired suppression that matches a finding. A hard-block grade is never suppressed."""
	if graded_on.hard(f.severity):
		return None
	try:
		clone = drift.clone_of(workspace, f.repo)
	except Refused:
		return None
	on = today()
	return next((s for s in suppressions(drift.locate(workspace, f.repo, clone)) if s.matches(f, on)), None)


# Proposals


def _runs(workspace: str, slug: str) -> list[Run]:
	return [r for r in registry.all_runs() if r.workspace == workspace and any(p.repo == slug for p in r.prs) and (r.folder / "ledger.sqlite").is_file()]


def _pr(run: Run, repo: str) -> str:
	return next(f"{p.repo}#{p.number}" for p in run.prs if p.repo == repo)


def _id(kind: str, key: dict[str, str]) -> str:
	return "L-" + hashlib.sha256(json.dumps([kind, key], sort_keys=True).encode()).hexdigest()[:8]


def _glob(paths: list[str]) -> str:
	if len(set(paths)) == 1:
		return paths[0]
	common = os.path.commonpath(paths)
	return f"{common}/**" if common else "**"


def proposals(workspace: str, slug: str, root: Path, profile: config.RepoConfig) -> list[Proposal]:
	runs = _runs(workspace, slug)
	return _suppression_proposals(runs, slug, suppressions(root)) + _gate_proposals(runs, slug, profile)


def _suppression_proposals(runs: list[Run], slug: str, active: list[Suppression]) -> list[Proposal]:
	dropped: dict[tuple[str, str], list[tuple[str, str, str, str]]] = {}
	for run in runs:
		graded_on = ledger.profile(run)
		for r in ledger.recorded(run):
			f = r.finding
			if r.outcome is not Outcome.dropped or f.repo != slug or (f.dropped_reason or "").startswith(SUPPRESSED) or graded_on.hard(f.severity):
				continue
			dropped.setdefault((f.prefix, f.check[0]), []).append((_pr(run, slug), f"{run.id} {f.id}", f.location.path, f.dropped_reason or ""))
	out = []
	on = today()
	for (tool, check), seen in sorted(dropped.items()):
		prs = sorted({pr for pr, *_ in seen})
		if len(prs) < MIN_PRS:
			continue
		paths = [path for _, _, path, _ in seen]
		glob = _glob(paths)
		if any(s.tool == tool and s.check == check and s.expires >= on and all(fnmatch(p, s.path) for p in paths) for s in active):
			continue
		key = {"tool": tool, "check": check, "path": glob}
		text = f"Suppress {tool} findings on check {check} at {glob} for {DAYS} days? They were dropped in {len(prs)} PRs: {', '.join(prs)}."
		evidence = [f"{where} at {path}: {reason[:160]}" for _, where, path, reason in seen]
		out.append(Proposal(id=_id("suppression", key), kind="suppression", key=key, text=text, evidence=evidence))
	return out


def _gate_proposals(runs: list[Run], slug: str, profile: config.RepoConfig) -> list[Proposal]:
	out = []
	for app, cfg in profile.apps.items():
		if not cfg.gates or not cfg.gates.classes:
			continue
		checked: dict[str, str] = {}  # PR to the run that checked it last
		carried: set[str] = set()
		for run in runs:
			listings = sorted((run.folder / "gate").glob(f"*-{profile.name}.{app}/routes-head.json"), key=lambda p: int(p.parent.name.split("-")[0]))
			if not listings:
				continue
			checked[_pr(run, slug)] = run.id
			carried |= {g for route in json.loads(listings[-1].read_text()) for g in route.get("gates", [])}
		if len(checked) < MIN_PRS:
			continue
		for cls, deps in cfg.gates.classes.items():
			if cls in carried:
				continue
			key = {"app": app, "class": cls}
			text = (
				f"Remove gate class {cls} from apps.{app}.gates.classes? No route carried it in the gate check of {len(checked)} PRs. "
				f"A renamed dependency looks the same, so check {deps} first."
			)
			evidence = [f"{run} checked {pr}: no route carries {cls}" for pr, run in sorted(checked.items())]
			out.append(Proposal(id=_id("gate_class", key), kind="gate_class", key=key, text=text, evidence=evidence))
	return out


# Decisions


def _decisions_path(workspace: str, slug: str) -> Path:
	return settings.home() / "setup" / f"learn-{workspace}-{slug.replace('/', '__')}.json"


def decisions(workspace: str, slug: str) -> dict[str, dict]:
	path = _decisions_path(workspace, slug)
	return json.loads(path.read_text()) if path.is_file() else {}


def pending(workspace: str, slug: str, root: Path, profile: config.RepoConfig) -> list[Proposal]:
	"""Proposals the person has not decided. A deferred one returns once it has more evidence than when deferred."""
	done = decisions(workspace, slug)

	def open_(p: Proposal) -> bool:
		d = done.get(p.id)
		return d is None or (d["decision"] == "later" and len(p.evidence) > d["evidence"])

	return [p for p in proposals(workspace, slug, root, profile) if open_(p)]


def decide(workspace: str, slug: str, root: Path, p: Proposal, decision: str, login: str | None, via: str) -> dict:
	"""Apply an approved proposal, or remember a rejected or deferred one. Only an approval changes the profile."""
	if decision == "approve":
		return _approve_suppression(root, p, login, via) if p.kind == "suppression" else _approve_gate_class(workspace, slug, root, p, login)
	done = decisions(workspace, slug)
	done[p.id] = {"decision": decision, "evidence": len(p.evidence), "at": propose._now()}
	propose._write(_decisions_path(workspace, slug), json.dumps(done, indent=1))
	return {}


def _approve_suppression(root: Path, p: Proposal, login: str | None, via: str) -> dict:
	existing = suppressions(root)
	n = 1 + max((int(s.id.split("-")[1]) for s in existing), default=0)
	on = today()
	new = Suppression(
		id=f"S-{n}",
		**p.key,
		reason=f"dropped as noise in {len(p.evidence)} findings across PRs; learned from {p.id}",
		expires=on + timedelta(days=DAYS),
		source=[e.split(" at ")[0] for e in p.evidence],
		confirmed_by=login,
		confirmed_at=propose._now(),
		via=via,
	)
	doc = {"suppressions": [s.model_dump(mode="json") for s in [*existing, new]]}
	path = propose._write(root / SUPPRESSIONS, yaml.safe_dump(doc, sort_keys=False))
	return {"written": [str(path)], "suppression": new.model_dump(mode="json")}


def _approve_gate_class(workspace: str, slug: str, root: Path, p: Proposal, login: str | None) -> dict:
	cfg_path = root / "config.yml"
	raw = config._read_yaml(cfg_path)
	app, cls = p.key["app"], p.key["class"]
	raw["apps"][app]["gates"]["classes"].pop(cls, None)
	lock = drift.read_lock(root).model_dump(mode="json", exclude_none=True)
	field = f"apps.{app}.gates.classes"
	lock["fields"][field] = config.FieldStatus(
		status="confirmed", source="learned", evidence=f"{p.id}: {cls} carried no route", confirmed_by=login, confirmed_at=propose._now()
	).model_dump(exclude_none=True)
	files = {"config.yml": yaml.safe_dump(raw, sort_keys=False), "setup.lock.json": json.dumps(lock, indent=1) + "\n"}
	with tempfile.TemporaryDirectory() as tmp:
		for rel, text in files.items():
			propose._write(Path(tmp) / ".gatekeeper" / rel, text)
		config.load_repo(workspace, slug, Path(tmp), external=False)
	return {"written": [str(propose._write(root / rel, text)) for rel, text in files.items()]}
