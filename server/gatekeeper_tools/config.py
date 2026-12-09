"""Workspace config: one committed file per repo plus one machine file per person.

`load_workspace` is the only place config files are read. Everything after it uses the parsed models.
"""

import json
import re
import stat
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator, model_validator

from gatekeeper_tools import settings
from gatekeeper_tools.model import RefusalCode, Refused, RepoSlug

Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,23}$")]
SUBSTITUTION = re.compile(r"\$\{([A-Z_]+)(?::([a-z0-9_.-]+))?\}")
SUBSTITUTIONS = {"PORT", "RUN_DB", "DB_URL", "RUN_SECRET", "REPO_DIR", "APP_DIR", "PROFILE_DIR", "URL", "SERVICE"}
WITH_ARG = {"URL", "SERVICE"}  # ${URL:<repo>[.<app>]} and ${SERVICE:<service name>}


class Strict(BaseModel):
	model_config = ConfigDict(extra="forbid", frozen=True)


class Process(Strict):
	cmd: str
	health_path: str | None = None
	shell: bool = False


class Build(Strict):
	install: str | None = None
	prebuild: list[str] = []
	build: str | None = None
	processes: dict[Name, Process] = Field({}, description="What starts the app's servers: at least one for a backend or frontend, none for a library")
	env_files: list[str] = Field([], description="Committed, repo-relative files of non-secret defaults, loaded first")
	fill_empty: bool = Field(False, description="Give empty keys from env_files a placeholder, so settings validate")
	env: dict[str, str] = {}


class Signup(Strict):
	"""Seed ladder rung 3: `setup_validate` signs each actor up through the app's public endpoint, as anon through http_as."""

	method: Literal["POST", "PUT"] = "POST"
	path: str
	user_field: str = "email"
	password_field: str = "password"
	extra: dict[str, str] = Field({}, description="constant fields the sign-up body also needs, e.g. an org name")


class Seed(Strict):
	"""command: the repo's own seed command, or a profile script piped to psql. sql: one file applied in one transaction."""

	strategy: Literal["command", "sql", "none"]
	command: str | None = None
	path: str | None = None
	signup: Signup | None = None

	@model_validator(mode="after")
	def _needs_its_field(self):
		if self.strategy == "command" and not self.command:
			raise ValueError("seed strategy command needs seed.command")
		if self.strategy == "sql" and not self.path:
			raise ValueError("seed strategy sql needs seed.path")
		return self


class Probe(Strict):
	name: Name
	sql_file: str
	expect: str


class Db(Strict):
	engine: Literal["postgres"] = "postgres"
	service: Name = Field("postgres", description="the entry in services that runs this database")
	extensions: list[Name] = []
	migrate: str
	seed: Seed
	probes: list[Probe] = []


class Service(Strict):
	"""A container the app needs, with the image taken from the workspace's CI."""

	name: Name
	image: str
	env: dict[str, str] = {}


class Login(Strict):
	method: Literal["POST"] = "POST"
	path: str
	body: Literal["json", "form"] = "json"
	user_field: str = "email"
	password_field: str = "password"


class Auth(Strict):
	kind: Literal["session_cookie", "bearer", "none"]
	login: Login | None = None
	token_from: str | None = Field(None, pattern=r"^(cookie|json):\S+$", description="cookie:<name> or json:<dotted path>")
	password: Literal["run", "dev_password_file"] = Field(
		"run", description="run: one password per run, given to seed and migrate as GATEKEEPER_ACTOR_PASSWORD. dev_password_file: the machine file's"
	)

	@model_validator(mode="after")
	def _login_for_kind(self):
		if self.kind != "none" and not self.login:
			raise ValueError(f"auth kind {self.kind} needs auth.login")
		if self.kind == "bearer" and not self.token_from:
			raise ValueError("auth kind bearer needs auth.token_from")
		return self


class Actor(Strict):
	login: str
	expect: dict[str, int] = Field({}, description="request label to expected status, e.g. control: 402")


class Actors(Strict):
	roles: dict[Name, Actor]
	free_actor: Name | None = None
	other_tenant: Name | None = None

	@model_validator(mode="after")
	def _named_actors_exist(self):
		for field in ("free_actor", "other_tenant"):
			name = getattr(self, field)
			if name is not None and name not in self.roles:
				raise ValueError(f"{field} {name!r} is not one of the roles")
		return self


class Control(Strict):
	method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
	path: str
	free_actor_status: int


class Gates(Strict):
	classes: dict[Name, list[str]]
	control: Control | None = None


class Scratch(Strict):
	env_set: dict[str, str] = {}
	env_blank: list[str] = []


class Ux(Strict):
	design_system: str | None = None
	rules_file: str | None = None
	tokens: list[str] = []
	reference_apps: list[str] = []
	viewports: list[int] = []
	dark_mode: bool = False
	routes_file: str | None = None


class Role(StrEnum):
	"""What an app is. A backend or frontend builds, then serves on a port. A library (a package, a CLI, an MCP server over
	stdio) only builds: it starts no process, its build marker is its health, and tools that reach a live server refuse it."""

	backend = "backend"
	frontend = "frontend"
	library = "library"

	@property
	def serves(self) -> bool:
		return self is not Role.library


class App(Strict):
	role: Role
	dir: str = "."
	entry: str | None = Field(
		None,
		description="What the adapter reads: fastapi an import string (main:app), django_drf the settings module, "
		"openapi_only and manual a file in the app dir, nextjs the app router dir when not app/ or src/app/",
	)
	adapters: list[Name] = []
	build: Build
	db: Db | None = None
	services: list[Service] = []
	auth: Auth | None = None
	actors: Actors | None = None
	gates: Gates | None = None
	scratch: Scratch = Scratch()
	ux: Ux = Ux()

	@model_validator(mode="after")
	def _fits_its_role(self):
		if self.role.serves and not self.build.processes:
			raise ValueError(f"a {self.role} app needs build.processes, the command that starts its server")
		server_only = {"build.processes": self.build.processes, "auth": self.auth, "actors": self.actors, "gates": self.gates}
		if not self.role.serves and (given := [name for name, value in server_only.items() if value]):
			raise ValueError(f"a library app starts no server, so it cannot have {', '.join(given)}")
		return self

	@model_validator(mode="after")
	def _db_names_a_service(self):
		if self.db and self.db.service not in {s.name for s in self.services}:
			raise ValueError(f"db.service {self.db.service!r} is not in services")
		return self

	@model_validator(mode="after")
	def _gate_control_needs_free_actor(self):
		if self.gates and self.gates.control and not (self.actors and self.actors.free_actor):
			raise ValueError("gates.control needs actors.free_actor")
		return self


class Switch(StrEnum):
	always = "always"
	on_trigger = "on_trigger"
	off = "off"


class Tools(Strict):
	gate_check: Switch = Switch.on_trigger
	semgrep: Switch = Switch.always
	hypothesis: Switch = Switch.on_trigger
	schemathesis: Switch = Switch.on_trigger
	tla: Switch = Switch.on_trigger
	ux_grid: Switch = Switch.always
	bombadil: Switch = Switch.off

	@field_validator("*", mode="before")
	@classmethod
	def _yaml_off(cls, value):
		"""YAML reads a bare `off` as false. Accept it as the `off` switch."""
		return Switch.off if value is False else value


class Trigger(Strict):
	"""When an on_trigger tool fires for a repo: a changed file matches a glob, or added lines hit the words often enough."""

	paths: list[str] = Field([], description="case-insensitive globs on repo paths; * also matches /")
	words: list[str] = Field([], description="regexes, counted case-insensitively over the diff's added lines")
	min_words: int = Field(1, ge=1)
	both: bool = Field(False, description="fire only when a path matches and the words reach min_words")

	@field_validator("words")
	@classmethod
	def _compiles(cls, words: list[str]) -> list[str]:
		for word in words:
			try:
				re.compile(word)
			except re.error as exc:
				raise ValueError(f"{word!r} is not a valid regex: {exc}") from exc
		return words


class Pair(Strict):
	repo: RepoSlug
	link: str | None = None


class BaseBranch(Strict):
	default: str
	stacked_prs: Literal["follow_actual_base"] = "follow_actual_base"


class Ci(Strict):
	provider: Literal["github_actions"] = "github_actions"
	trust_checks: list[str] = []
	ignore: list[str] = []


class RepoConfig(Strict):
	version: Literal[1]
	workspace: Name
	repo: RepoSlug
	name: Name = Field(description="Short name used in run IDs and ${URL:...}")
	pairs_with: list[Pair] = []
	base_branch: BaseBranch
	apps: dict[Name, App] = Field(min_length=1)
	ci: Ci = Ci()
	sensitive_file: str | None = None
	tools: Tools = Tools()
	triggers: dict[str, Trigger] = Field({}, description="per tool, replaces the built-in trigger rule")
	severity_profile: Literal["v1", "v2"] = "v2"
	tracker: str | None = None

	@field_validator("triggers")
	@classmethod
	def _trigger_names_a_tool(cls, triggers: dict[str, Trigger]) -> dict[str, Trigger]:
		if unknown := sorted(set(triggers) - set(Tools.model_fields)):
			raise ValueError(f"no tool named {unknown}; tools are {sorted(Tools.model_fields)}")
		return triggers


class FieldStatus(Strict):
	status: Literal["confirmed", "default", "inferred", "asked"]
	source: Literal["discovered", "asked", "learned", "default"]
	evidence: str | None = None
	confirmed_by: str | None = None
	confirmed_at: str | None = None


class SetupLock(Strict):
	version: Literal[1]
	fields: dict[str, FieldStatus] = {}
	fingerprint: dict[str, str] = {}
	seen: dict[str, Any] = Field({}, description="What the scan saw per field at the last confirm. `setup_drift` diffs a new scan against it")


class MachineWorkspace(Strict):
	"""~/.config/gatekeeper/workspaces/<name>.yml. Paths only, never secret values."""

	repos: dict[RepoSlug, Path]
	env_files: dict[str, Path] = Field({}, description="key is owner/repo or owner/repo:app")
	dev_password_file: Path | None = None
	postgres: Literal["local", "services-container"] = "services-container"
	external_profiles: bool = False


class RepoProfile(BaseModel):
	config: RepoConfig
	lock: SetupLock
	clone: Path
	profile_dir: Path

	def status(self, dotted: str) -> str:
		entry = self.lock.fields.get(dotted)
		return entry.status if entry else "unknown"


class Workspace(BaseModel):
	name: str
	machine: MachineWorkspace
	repos: dict[str, RepoProfile]

	def repo(self, slug: str) -> RepoProfile:
		if slug not in self.repos:
			raise Refused(RefusalCode.not_configured, f"{slug} is not in workspace {self.name}. Run /gatekeeper-setup.")
		return self.repos[slug]


SECRET_KEY = re.compile(r"(SECRET|TOKEN|PASSWORD|PASSWD|API_?KEY|PRIVATE_?KEY|CREDENTIAL)", re.IGNORECASE)
SECRET_VALUE = re.compile(
	r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|sk-[A-Za-z0-9_-]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}"
	r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.|://[^/\s:@]+:[^/\s@]+@)"
)


# Keys whose names look secret but whose values pick a source or name a field, e.g. auth.password: run.
FIELD_CHOICE = re.compile(r"^[a-z_]{1,32}$")
FIELD_CHOICES = {
	"auth.password": FIELD_CHOICE,
	"login.password_field": FIELD_CHOICE,
	"signup.password_field": FIELD_CHOICE,
	"auth.token_from": re.compile(r"^(cookie|json):[A-Za-z0-9_.-]{1,64}$"),
}


def find_secrets(node, path: str = "") -> list[str]:
	"""Dotted paths of values that look like literal secrets. Config may hold paths and names, never values."""
	hits: list[str] = []
	if isinstance(node, dict):
		for key, value in node.items():
			child = f"{path}.{key}" if path else str(key)
			names_a_field = any(child.endswith(key) and choice.fullmatch(str(value)) for key, choice in FIELD_CHOICES.items())
			if isinstance(value, str) and SECRET_KEY.search(str(key)) and value and not SUBSTITUTION.fullmatch(value) and not names_a_field:
				hits.append(child)
			else:
				hits.extend(find_secrets(value, child))
	elif isinstance(node, list):
		for i, value in enumerate(node):
			hits.extend(find_secrets(value, f"{path}[{i}]"))
	elif isinstance(node, str) and SECRET_VALUE.search(node):
		hits.append(path)
	return hits


def check_substitutions(config: RepoConfig) -> list[str]:
	bad: list[str] = []
	services = {svc.name for app in config.apps.values() for svc in app.services}

	def walk(node, path):
		if isinstance(node, BaseModel):
			for key in type(node).model_fields:
				walk(getattr(node, key), f"{path}.{key}" if path else key)
		elif isinstance(node, dict):
			for key, value in node.items():
				walk(value, f"{path}.{key}")
		elif isinstance(node, list):
			for i, value in enumerate(node):
				walk(value, f"{path}[{i}]")
		elif isinstance(node, str):
			for name, arg in SUBSTITUTION.findall(node):
				if name not in SUBSTITUTIONS or (name in WITH_ARG) != bool(arg) or (name == "SERVICE" and arg not in services):
					bad.append(f"{path}: ${{{name}{':' + arg if arg else ''}}}")

	walk(config, "")
	return bad


def _read_yaml(path: Path) -> dict:
	try:
		data = yaml.safe_load(path.read_text())
	except yaml.YAMLError as exc:
		raise Refused(RefusalCode.bad_config, f"{path}: not valid YAML: {exc}") from exc
	if not isinstance(data, dict):
		raise Refused(RefusalCode.bad_config, f"{path}: expected a mapping at the top level")
	return data


def _parse(model, data: dict, path: Path):
	try:
		return model.model_validate(data)
	except ValidationError as exc:
		problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
		raise Refused(RefusalCode.bad_config, f"{path}: {problems}") from exc


def _check_secret_file(path: Path, label: str) -> None:
	if not path.is_file():
		raise Refused(RefusalCode.bad_config, f"{label} {path} does not exist")
	if path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
		raise Refused(RefusalCode.bad_config, f"{label} {path} is readable by others. Run: chmod 600 {path}")


def profile_root(workspace: str, slug: str, clone: Path, external: bool) -> Path:
	"""Where a repo's config.yml, setup.lock.json and profile/ live: in the clone, or per person when external."""
	return settings.config_dir() / "workspaces" / workspace / slug.replace("/", "__") if external else clone / ".gatekeeper"


def machine_path(workspace: str) -> Path:
	return settings.config_dir() / "workspaces" / f"{workspace}.yml"


def load_repo(workspace: str, slug: str, clone: Path, external: bool) -> RepoProfile:
	root = profile_root(workspace, slug, clone, external)
	path = root / "config.yml"
	if not path.is_file():
		raise Refused(RefusalCode.not_configured, f"no config at {path}. Run /gatekeeper-setup.")
	raw = _read_yaml(path)
	if leaks := find_secrets(raw):
		raise Refused(RefusalCode.secret_in_config, f"{path}: literal secrets at {', '.join(leaks)}. Keep values in env files.")
	config = _parse(RepoConfig, raw, path)
	if config.workspace != workspace or config.repo != slug:
		raise Refused(RefusalCode.bad_config, f"{path} says {config.workspace}/{config.repo}, expected {workspace}/{slug}")
	if bad := check_substitutions(config):
		raise Refused(RefusalCode.bad_config, f"{path}: unknown substitutions: {'; '.join(bad)}")
	lock_path = root / "setup.lock.json"
	lock = _parse(SetupLock, json.loads(lock_path.read_text()), lock_path) if lock_path.is_file() else SetupLock(version=1)
	return RepoProfile(config=config, lock=lock, clone=clone, profile_dir=root / "profile")


WORKSPACE_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,23}$")


def load_workspace(name: str) -> Workspace:
	if not WORKSPACE_NAME.match(name):
		raise Refused(RefusalCode.bad_input, f"workspace name {name!r} must match {WORKSPACE_NAME.pattern}")
	path = machine_path(name)
	if not path.is_file():
		raise Refused(RefusalCode.not_configured, f"no workspace file {path}. Run /gatekeeper-setup.")
	machine = _parse(MachineWorkspace, _read_yaml(path), path)
	for key, env_file in machine.env_files.items():
		_check_secret_file(env_file, f"env file for {key}")
	if machine.dev_password_file:
		_check_secret_file(machine.dev_password_file, "dev password file")
	repos = {slug: load_repo(name, slug, clone, machine.external_profiles) for slug, clone in machine.repos.items()}
	names = [r.config.name for r in repos.values()]
	if len(set(names)) != len(names):
		raise Refused(RefusalCode.bad_config, f"repo short names must be unique in a workspace: {names}")
	for profile in repos.values():
		for pair in profile.config.pairs_with:
			if pair.repo not in repos:
				raise Refused(RefusalCode.bad_config, f"{profile.config.repo} pairs with {pair.repo}, which is not in the workspace file")
	for profile in repos.values():
		for app_name, app in profile.config.apps.items():
			if app.auth and app.auth.password == "dev_password_file" and not machine.dev_password_file:
				raise Refused(RefusalCode.bad_config, f"{profile.config.repo}:{app_name} reads the dev password file, and {path} names none")
	refs = app_refs(repos.values())
	for profile in repos.values():
		for arg in url_args(profile.config):
			if arg not in refs:
				raise Refused(RefusalCode.bad_config, f"{profile.config.repo}: ${{URL:{arg}}} names no app that serves. Known: {sorted(refs)}")
	return Workspace(name=name, machine=machine, repos=repos)


def app_refs(profiles) -> set[str]:
	"""What ${URL:...} may name: `<repo name>.<app>` for every app that serves, plus `<repo name>` alone when that is the repo's one app."""
	refs: set[str] = set()
	for profile in profiles:
		apps = profile.config.apps
		refs.update(f"{profile.config.name}.{name}" for name, app in apps.items() if app.role.serves)
		if len(apps) == 1 and next(iter(apps.values())).role.serves:
			refs.add(profile.config.name)
	return refs


def url_args(config: RepoConfig) -> list[str]:
	text = json.dumps(config.model_dump(mode="json"))
	return [arg for name, arg in SUBSTITUTION.findall(text) if name == "URL"]
