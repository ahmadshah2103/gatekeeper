"""`/gatekeeper-setup` propose and interview: a repo's scan becomes a profile that a person confirms, one step per call.

The state file is the interview. Each step asks the person one thing, and the answer is saved before the call returns,
so a stopped setup resumes at the next unanswered step. The steps, in order:

- screen: every found and inferred value with its evidence, confirmed at once. Fields the person names become questions.
- batch: up to 5 questions, grouped by theme, each with a default. A skip leaves a named gap, unless the field is required.
- write: compose the config, check it with the real loader, then write it. Fields the loader rejects are asked again.
"""

import copy
import hashlib
import json
import re
import tempfile
import types
from datetime import UTC, datetime
from enum import StrEnum
from itertools import groupby
from pathlib import Path
from typing import Annotated, Any, Literal, Union, get_args, get_origin

import yaml
from pydantic import BaseModel, ValidationError

from gatekeeper_tools import config, settings
from gatekeeper_tools.model import RefusalCode, Refused, RepoSlug
from gatekeeper_tools.scan.facts import Evidence, ScanResult, Status

BATCH = 5
SKIP = {"", "skip"}
SENSITIVE = "sensitive-files.yml"
REQUIRED = re.compile(r"^(name|apps|base_branch\.default|apps\.[^.]+\.build\.processes)$")
# Facts the config reads through a transform in `compose`, not at their own dotted path.
SPECIAL = re.compile(r"^(sensitive\.tier[12]|apps\.[^.]+\.(actors\.suspended|services\.redis))$")
# Questions come grouped: how to run it, who the actors are, what is sensitive and which tools run, then UX.
THEMES = (
	{"name", "apps", "base_branch", "pairs_with", "entry", "adapters", "build", "db", "services"},
	{"auth", "actors", "gates", "scratch"},
	{"sensitive", "ci", "tools"},
)


class Decision(StrEnum):
	pending = "pending"
	confirmed = "confirmed"  # a found or inferred value the person approved on the screen
	answered = "answered"
	skipped = "skipped"  # a named gap: the profile leaves it out


SETTLED = {Decision.confirmed, Decision.answered}


class Item(BaseModel):
	field: str
	scanned: Status
	ask: bool  # needs a question: the scan asked, the person named it on the screen, or the loader rejected it
	config: bool  # a config key reads it. The rest are shown on the screen and kept in the lock only.
	required: bool = False
	value: Any = None
	evidence: list[Evidence] = []
	question: str | None = None
	candidates: list[Any] = []
	decision: Decision = Decision.pending
	note: str | None = None

	def default(self) -> Any:
		return self.candidates[0] if self.candidates else None


class Entry(BaseModel):
	at: str
	step: Literal["screen", "batch", "write"]
	via: Literal["elicitation", "chat"]
	fields: list[str]


class State(BaseModel):
	version: Literal[1] = 1
	workspace: str
	repo: RepoSlug
	path: str
	head: str | None
	mode: Literal["setup", "update"] = "setup"  # an update asks only about what drifted, and patches the written profile
	revision: int = 0
	items: list[Item]
	seen: dict[str, Any] = {}  # every scanned value, kept in the lock for `setup_drift`
	log: list[Entry] = []
	written: str | None = None

	def item(self, field: str) -> Item | None:
		return next((i for i in self.items if i.field == field), None)


class Step(BaseModel):
	kind: Literal["screen", "batch", "write", "done"]
	items: list[Item] = []
	number: int = 0


def state_path(workspace: str, slug: str) -> Path:
	return settings.home() / "setup" / f"state-{workspace}-{slug.replace('/', '__')}.json"


def load(workspace: str, slug: str) -> State | None:
	path = state_path(workspace, slug)
	return State.model_validate_json(path.read_text()) if path.is_file() else None


def save(state: State) -> None:
	state.revision += 1
	_write(state_path(state.workspace, state.repo), state.model_dump_json(indent=1))


def reset(workspace: str, slug: str) -> None:
	state_path(workspace, slug).unlink(missing_ok=True)


def short_name(slug: str) -> str:
	name = re.sub(r"[^a-z0-9_-]+", "-", slug.split("/")[1].lower()).lstrip("-_0123456789")[:24].rstrip("-_")
	return name or "repo"


def from_scan(scan: ScanResult, workspace: str, path: str) -> State:
	name = Item(field="name", scanned=Status.inferred, ask=False, config=True, required=True, value=short_name(scan.repo), note="from the repo's name")
	items = [name]
	for fact in scan.facts:
		reads = reads_config(fact.field)
		item = Item(
			field=fact.field,
			scanned=fact.status,
			ask=fact.status is Status.ask,
			config=reads,
			required=bool(REQUIRED.match(fact.field)),
			value=fact.value,
			evidence=fact.evidence,
			question=fact.question,
			candidates=fact.candidates,
		)
		if item.ask and not reads:
			item.decision, item.note = Decision.skipped, "No config key reads this yet, so it is not asked."
		items.append(item)
	state = State(workspace=workspace, repo=scan.repo, path=path, head=scan.head, items=items, seen=seen_of(scan))
	_require_processes(state)
	return state


def seen_of(scan: ScanResult) -> dict[str, Any]:
	"""What the scan saw per field, as the committed lock keeps it. A value that looks like a secret is kept as its hash."""
	seen: dict[str, Any] = {}
	for fact in scan.facts:
		value = fact.value
		if config.find_secrets(_nest(fact.field, value)):
			value = "sha256:" + hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
		seen[fact.field] = value
	return seen


def reads_config(field: str) -> bool:
	"""Whether the dotted field names a key of `RepoConfig`, walking models and dict values."""
	if SPECIAL.match(field):
		return True
	node: Any = config.RepoConfig
	for part in field.split("."):
		node = _unwrap(node)
		if isinstance(node, type) and issubclass(node, BaseModel):
			if part not in node.model_fields:
				return False
			node = node.model_fields[part].annotation
		elif get_origin(node) is dict:
			node = get_args(node)[1]
		else:
			return False
	return True


def _unwrap(tp: Any) -> Any:
	while True:
		if get_origin(tp) is Annotated:
			tp = get_args(tp)[0]
		elif get_origin(tp) in (Union, types.UnionType) and len(args := [a for a in get_args(tp) if a is not type(None)]) == 1:
			tp = args[0]
		else:
			return tp


def next_step(state: State) -> Step:
	if state.written:
		return Step(kind="done")
	if screen := [i for i in state.items if not i.ask and i.decision is Decision.pending]:
		return Step(kind="screen", items=screen)
	pending = sorted((i for i in state.items if i.ask and i.decision is Decision.pending), key=theme)
	if not pending:
		return Step(kind="write")
	batch: list[Item] = []
	for _, group in groupby(pending, key=theme):
		group = list(group)
		if batch and len(batch) + len(group) > BATCH:
			break
		batch += group[: BATCH - len(batch)]
		if len(batch) == BATCH:
			break
	return Step(kind="batch", items=batch, number=1 + sum(e.step == "batch" for e in state.log))


def theme(item: Item) -> int:
	parts = item.field.split(".")
	key = parts[2] if parts[0] == "apps" and len(parts) > 2 else parts[0]
	return next((n for n, names in enumerate(THEMES) if key in names), len(THEMES))


def confirm_screen(state: State, step: Step, change: list[str], via: str) -> None:
	"""Confirm every value on the screen, except the named ones, which become questions with their value as default."""
	named = _named(step.items, change)
	for item in step.items:
		if item.field not in named:
			item.decision = Decision.confirmed
		elif item.config:
			_reopen(item, "You asked to change this on the confirm screen.")
		else:
			item.decision, item.note = Decision.skipped, "Marked wrong on the confirm screen. No config key reads it."
	_require_processes(state)
	_log(state, "screen", via, [i.field for i in step.items])


def _named(items: list[Item], names: list[str]) -> set[str]:
	"""A name picks the field itself, any field ending in `.name`, or every field under it."""
	picked: set[str] = set()
	unknown = []
	for raw in names:
		name = raw.strip()
		if not name:
			continue
		hits = {i.field for i in items if i.field == name or i.field.endswith("." + name) or i.field.startswith(name + ".")}
		if not hits:
			unknown.append(name)
		picked |= hits
	if unknown:
		raise Refused(RefusalCode.bad_input, f"no field on the screen matches {unknown}. Nothing was confirmed.")
	return picked


def answer_batch(state: State, step: Step, answers: dict[str, str], via: str) -> None:
	"""Apply the person's answers, by field. A required field cannot be skipped, and a secret is never stored."""
	fields = [i.field for i in step.items]
	if unknown := sorted(set(answers) - set(fields)):
		raise Refused(RefusalCode.bad_input, f"{unknown} are not in batch {step.number}, which asks {fields}. Nothing was saved.")
	for item in step.items:
		if item.field not in answers:
			continue
		text = str(answers[item.field]).strip()
		if text.lower() in SKIP:
			if item.required:
				item.note = "Required: the profile does not load without it."
			else:
				item.decision, item.note = Decision.skipped, "Skipped by the person: a named gap."
			continue
		value = parse(text, item.default())
		if config.find_secrets(_nest(item.field, value)):
			item.note = "That looks like a secret. Setup stores paths and names, never secret values."
			continue
		item.value, item.decision, item.note = value, Decision.answered, None
	_require_processes(state)
	_log(state, "batch", via, [f for f in fields if f in answers])


def parse(text: str, default: Any) -> Any:
	"""YAML, so lists and mappings can be typed. A field whose default is text keeps the answer as typed."""
	if isinstance(default, str):
		return text
	try:
		return yaml.safe_load(text)
	except yaml.YAMLError:
		return text


def render(value: Any) -> str:
	if value is None:
		return ""
	return value if isinstance(value, str) else json.dumps(value)


def _nest(field: str, value: Any) -> dict:
	for part in reversed(field.split(".")):
		value = {part: value}
	return value


def _reopen(item: Item, note: str, required: bool = False) -> None:
	if item.value is not None and item.value not in item.candidates:
		item.candidates = [item.value, *item.candidates]
	item.question = item.question or f"Confirm or correct {item.field}."
	item.ask, item.value, item.decision, item.note = True, None, Decision.pending, note
	item.required = item.required or required


def _require_processes(state: State) -> None:
	"""Every app that serves needs a start command. An app named by an answer gets the question the scan could not ask."""
	apps = state.item("apps")
	if not (apps and apps.decision in SETTLED and isinstance(apps.value, dict)):
		return
	for name, app in apps.value.items():
		field = f"apps.{name}.build.processes"
		role = app.get("role") if isinstance(app, dict) else None
		if role in config.Role and not config.Role(role).serves:
			continue
		if not state.item(field):
			question = "What starts this app's server? Give {web: {cmd: ...}}, with ${PORT} for its port."
			state.items.append(Item(field=field, scanned=Status.ask, ask=True, config=True, required=True, question=question))


def _log(state: State, step: str, via: str, fields: list[str]) -> None:
	state.log.append(Entry(at=_now(), step=step, via=via, fields=fields))


def _now() -> str:
	return datetime.now(UTC).isoformat(timespec="seconds")


# The write


class Target(BaseModel):
	root: Path
	external: bool
	machine_file: Path
	machine: dict

	def existing(self, state: State) -> list[str]:
		"""What a write would replace: profile files already there, or the machine file naming another clone. An update
		replaces nothing whole: it patches the profile with the changes the person confirmed."""
		if state.mode == "update":
			return []
		found = [str(self.root / f) for f in ("config.yml", "setup.lock.json") if (self.root / f).exists()]
		mapped = (self.machine.get("repos") or {}).get(state.repo)
		if mapped is not None and str(mapped) != state.path:
			found.append(f"{self.machine_file} maps {state.repo} to {mapped}")
		return found


def target(state: State) -> Target:
	path = config.machine_path(state.workspace)
	machine = (yaml.safe_load(path.read_text()) or {}) if path.is_file() else {}
	external = bool(machine.get("external_profiles"))
	root = config.profile_root(state.workspace, state.repo, Path(state.path), external)
	return Target(root=root, external=external, machine_file=path, machine=machine)


def compose(state: State, sensitive_path: str) -> tuple[dict, dict, list[str], dict[str, str]]:
	"""The config the settled items describe, the sensitive tiers, the derived fields, and problems by field."""
	cfg: dict = {"version": 1, "workspace": state.workspace, "repo": state.repo}
	sensitive: dict = {}
	problems: dict[str, str] = {}
	settled = [i for i in state.items if i.config and i.decision in SETTLED and i.value is not None]
	for item in sorted(settled, key=lambda i: i.field.count(".")):
		parts, value = item.field.split("."), copy.deepcopy(item.value)
		if parts[0] == "sensitive":
			sensitive[parts[1]] = value
		elif parts[-2:] == ["services", "redis"]:
			services = _put(cfg, parts[:-1], None, problems, item.field)
			if isinstance(services, list):
				services.append({"name": "redis", "image": value})
		else:
			if parts[-2:] == ["actors", "roles"] and isinstance(value, list):
				value = {str(role): {} for role in value}
			_put(cfg, parts, value, problems, item.field)
	derived: list[str] = []
	for name, app in (cfg.get("apps") or {}).items():
		if not isinstance(app, dict):
			continue
		engine = state.item(f"apps.{name}.db.engine")
		if engine and engine.decision in SETTLED and not engine.value:
			app.pop("db", None)
		if isinstance(app.get("actors"), dict):
			derived += _actors(state, name, app, problems)
	if sensitive:
		cfg["sensitive_file"] = sensitive_path
	return cfg, sensitive, derived, problems


def _put(cfg: dict, parts: list[str], value: Any, problems: dict[str, str], field: str) -> Any:
	"""Set `value` at the dotted path. With `value` None, return the list there, made if missing."""
	node = cfg
	for part in parts[:-1]:
		node = node.setdefault(part, {})
		if not isinstance(node, dict):
			problems[field] = f"{part} is not a mapping, so {field} has nowhere to go"
			return None
	if value is None:
		return node.setdefault(parts[-1], [])
	node[parts[-1]] = value
	return value


def _actors(state: State, name: str, app: dict, problems: dict[str, str]) -> list[str]:
	"""Fold the suspended answer into the roles, and give every actor a login and the free actor its plan refusal."""
	prefix = f"apps.{name}.actors"
	actors = app["actors"]
	roles = actors.setdefault("roles", {})
	if not isinstance(roles, dict):
		return []
	suspended = actors.pop("suspended", None)
	if isinstance(suspended, str):
		suspended = {suspended: None}
	if suspended is not None and not isinstance(suspended, dict):
		problems[f"{prefix}.suspended"] = "Give the actor and the status its requests get, e.g. {suspended: 403}."
		suspended = None
	for actor, status in (suspended or {}).items():
		role = roles.setdefault(str(actor), {})
		if status is not None:
			role.setdefault("expect", {})["any"] = status
	for key in ("free_actor", "other_tenant"):
		if isinstance(actors.get(key), str):
			roles.setdefault(actors[key], {})
	derived: list[str] = []
	gates = app.get("gates") if isinstance(app.get("gates"), dict) else {}
	control = gates.get("control")
	free = actors.get("free_actor")
	plan_gated = "plan" in (gates.get("classes") or {}) and isinstance(control, dict) and "free_actor_status" in control
	if isinstance(free, str) and plan_gated and "plan" not in roles[free].setdefault("expect", {}):
		roles[free]["expect"]["plan"] = control["free_actor_status"]
		derived.append(f"{prefix}.roles.{free}.expect.plan")
	for role_name, role in roles.items():
		if isinstance(role, dict) and "login" not in role:
			role["login"] = f"{role_name}@{state.workspace}.test"
			derived.append(f"{prefix}.roles.{role_name}.login")
	return derived


def problems_of(cfg: dict) -> dict[str, str]:
	"""What the loader's own models and checks reject, by dotted field."""
	found = {_dotted(path): "looks like a literal secret. Give a path or a ${...} substitution." for path in config.find_secrets(cfg)}
	try:
		model = config.RepoConfig.model_validate(cfg)
	except ValidationError as exc:
		for err in exc.errors():
			found.setdefault(".".join(map(str, err["loc"])), f"{err['msg']} ({err['type']})")
		return found
	for bad in config.check_substitutions(model):
		path, sub = bad.split(": ", 1)
		found.setdefault(_dotted(path), f"{sub} is not a known substitution: {sorted(config.SUBSTITUTIONS)}")
	return found


def _dotted(path: str) -> str:
	return re.sub(r"\[(\d+)\]", r".\1", path).strip(".")


def reopen_for(state: State, problems: dict[str, str]) -> list[str]:
	"""Turn each rejected field back into a required question. Returns the fields reopened; raises if one maps to none."""
	reopened: list[str] = []
	unmapped: list[str] = []
	for loc, msg in problems.items():
		items = _items_for(state, loc, msg)
		if not items:
			unmapped.append(f"{loc}: {msg}")
		for item in items:
			_reopen(item, f"The config loader rejected it: {loc}: {msg}", required=True)
			reopened.append(item.field)
	if unmapped:
		raise Refused(RefusalCode.bad_config, f"the draft does not load, and no question covers {unmapped}. Call again with restart.")
	return sorted(set(reopened))


def _items_for(state: State, loc: str, msg: str) -> list[Item]:
	"""The items to ask again for a loader error at `loc`: the field itself, the fields the message names, or the
	nearest field holding it. A missing key no item holds becomes a new question."""
	if exact := state.item(loc):
		return [exact]
	under = [
		i
		for i in state.items
		if i.config and i.field.startswith(loc + ".") and (_word(i.field[len(loc) + 1 :], msg) or "." + i.field[len(loc) + 1 :].split(".")[0] in msg)
	]
	if under:
		return under
	holder = max((i for i in state.items if i.config and loc.startswith(i.field + ".") and i.field != "apps"), key=lambda i: len(i.field), default=None)
	if holder:
		return [holder]
	if "(missing)" in msg:
		item = Item(field=loc, scanned=Status.ask, ask=True, config=True, question=f"The profile needs {loc}. What is it?")
		state.items.append(item)
		return [item]
	return []


def _word(text: str, msg: str) -> bool:
	return re.search(rf"(?<![\w.]){re.escape(text)}(?![\w])", msg) is not None


def lock_of(state: State, derived: list[str], login: str | None) -> dict:
	now = _now()
	fields = {}
	for item in state.items:
		if item.decision in SETTLED:
			fields[item.field] = config.FieldStatus(
				status="confirmed",
				source="discovered" if item.decision is Decision.confirmed else "asked",
				evidence="; ".join(_evidence(e) for e in item.evidence)[:500] or item.note,
				confirmed_by=login,
				confirmed_at=now,
			)
	for field in derived:
		fields[field] = config.FieldStatus(status="default", source="default", evidence="derived by setup from the confirmed actors")
	lock = config.SetupLock(version=1, fields=fields, fingerprint={"head": state.head} if state.head else {}, seen=state.seen)
	return lock.model_dump(mode="json", exclude_none=True)


def _evidence(ev: Evidence) -> str:
	return f"{ev.file}:{ev.line} {ev.text}" if ev.file else f"{ev.api} {ev.text}"


def write(state: State, where: Target, login: str | None, via: str) -> dict:
	"""Write the profile once every required field is settled and the real loader accepts it.

	Returns `reopened` when the loader rejected fields, which are now questions again, and nothing was written."""
	if unsettled := [i.field for i in state.items if i.required and i.decision not in SETTLED]:
		raise Refused(RefusalCode.bad_state, f"required fields are not settled yet: {unsettled}")
	sensitive_path = str(where.root / "profile" / SENSITIVE) if where.external else f".gatekeeper/profile/{SENSITIVE}"
	cfg, sensitive, derived, problems = compose(state, sensitive_path)
	problems = {**problems_of(cfg), **problems}
	if problems:
		return {"reopened": reopen_for(state, problems)}
	files = {"config.yml": yaml.safe_dump(cfg, sort_keys=False), "setup.lock.json": json.dumps(lock_of(state, derived, login), indent=1) + "\n"}
	if sensitive:
		files[f"profile/{SENSITIVE}"] = yaml.safe_dump(sensitive, sort_keys=False)
	machine = {**where.machine, "repos": {**(where.machine.get("repos") or {}), state.repo: state.path}}
	config.MachineWorkspace.model_validate(machine)
	with tempfile.TemporaryDirectory() as tmp:
		for rel, text in files.items():
			_write(Path(tmp) / ".gatekeeper" / rel, text)
		config.load_repo(state.workspace, state.repo, Path(tmp), external=False)
	written = [str(_write(where.root / rel, text)) for rel, text in files.items()]
	if machine != where.machine:
		written.append(str(_write(where.machine_file, yaml.safe_dump(machine, sort_keys=False))))
	state.written = str(where.root / "config.yml")
	_log(state, "write", via, written)
	gaps = [i.field for i in state.items if i.config and i.decision is Decision.skipped]
	return {"written": written, "derived": derived, "gaps": gaps}


def _write(path: Path, text: str) -> Path:
	path.parent.mkdir(parents=True, exist_ok=True)
	tmp = path.with_suffix(path.suffix + ".tmp")
	tmp.write_text(text)
	tmp.replace(path)
	return path


# What the person sees


def screen_text(state: State, items: list[Item]) -> str:
	lines = [f"{state.repo} at {state.path}: what setup found. Right?", ""]
	for item in items:
		tag = item.scanned.value if item.config else f"{item.scanned.value}, shown only"
		lines.append(f"- {item.field} = {_short(render(item.value))}  [{tag}]")
		lines += [f"    {_short(_evidence(e))}" for e in item.evidence[:2]]
		if item.note:
			lines.append(f"    {item.note}")
	questions = sum(i.ask and i.decision is Decision.pending for i in state.items)
	lines += ["", f"{questions} questions follow, in batches of up to {BATCH}."]
	lines.append("Approve to confirm every value above. Name a field in change to be asked about it instead.")
	return "\n".join(lines)


def questions(step: Step) -> list[dict]:
	return [
		{"field": i.field, "question": i.question, "default": render(i.default()), "required": i.required, "note": i.note, "seen": [_evidence(e) for e in i.evidence[:2]]}
		for i in step.items
	]


def batch_text(step: Step) -> str:
	lines = [f"Batch {step.number}: each question has a default. Answer skip to leave a named gap. Lists and mappings take YAML."]
	for n, q in enumerate(questions(step), 1):
		lines.append(f"{n}. {q['field']}{' (required)' if q['required'] else ''}: {q['question']}")
		lines += [f"   {line}" for line in ([q["note"]] if q["note"] else []) + [_short(s) for s in q["seen"]]]
	return "\n".join(lines)


def _short(text: str, limit: int = 160) -> str:
	return text if len(text) <= limit else text[: limit - 3] + "..."
