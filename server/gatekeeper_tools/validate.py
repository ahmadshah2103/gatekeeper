"""`setup_validate`: a smoke run of one repo's profile through the review tools, with a fix-it for the first step that fails.

Steps run in order and stop at the first FAIL; teardown runs whatever happened. A failure names the profile field to change
and says what to do in plain words. When the configured seed fails, the seed ladder tries rung 3 (each actor signs up through
the app, by http_as) and then rung 4 (SQL drafted from the schema into the profile's seed/drafted.sql), and the report names
the rung that seeded.
"""

import json
import re
import time
from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel

from gatekeeper_tools import (
	artifacts,
	build,
	gates,
	procenv,
	registry,
	runs,
	secrets,
	services,
	settings,
	tools_build,
	tools_db,
	tools_http,
	tools_runs,
	tools_teardown,
	worktrees,
)
from gatekeeper_tools import db as dbops
from gatekeeper_tools.adapters import base
from gatekeeper_tools.config import RepoProfile, Role, Seed, Workspace, load_workspace
from gatekeeper_tools.model import Artifact, PrRef, PrState, RefusalCode, Refused, Run, ToolResult

DRAFTED = "seed/drafted.sql"
GATE_FLAG = re.compile(r"GATE|PLAN|BILLING|PAYWALL|ENTITLE|FEATURE|FLAG", re.IGNORECASE)
LOGIN_STATUS = re.compile(r"^login as \S+ on \S+ got (\d{3})")
BUILD_STEP = re.compile(r"^[a-z0-9_-]+\.(?P<app>[a-z0-9_-]+) (?P<step>install|prebuild(?P<i>\d+)|build) exited")
PROC = re.compile(r"^head\.[a-z0-9_-]+\.(?P<app>[a-z0-9_-]+)\.(?P<proc>[a-z0-9_-]+) (?P<how>exited|did not answer)")
TAIL = 600


class Status(StrEnum):
	ok = "ok"
	warn = "warn"
	fail = "fail"
	skip = "skip"


class Step(BaseModel):
	n: int
	name: str
	status: Status
	detail: str
	field: str | None = None
	fix: str | None = None
	seconds: float = 0


class SeedAttempt(BaseModel):
	app: str
	rung: str
	ok: bool
	detail: str


class Report(BaseModel):
	workspace: str
	repo: str
	pr: int | None
	run: str | None
	passed: bool
	seed_rungs: dict[str, str]
	seed_attempts: list[SeedAttempt]
	steps: list[Step]


@dataclass
class Outcome:
	status: Status
	detail: str
	field: str | None = None
	fix: str | None = None


class Fail(Exception):
	"""A step failed because of one profile field, with what to change in plain words."""

	def __init__(self, field: str | None, problem: str, fix: str):
		super().__init__(problem)
		self.outcome = Outcome(Status.fail, problem, field, fix)


@contextmanager
def blame(field: str | None, fix: str):
	"""Turn a refusal inside the block into a failure of one profile field."""
	try:
		yield
	except Refused as exc:
		raise Fail(field, exc.refusal.reason, fix) from exc


def need(result: ToolResult) -> ToolResult:
	"""A tool's result, or its refusal raised again, so a step reads tools and core calls the same way."""
	if not result.ok:
		raise Refused(result.refusal.code if result.refusal else RefusalCode.command_failed, result.summary)
	return result


class Smoke:
	"""What the steps share: the workspace, the repo's apps, and the run once it exists."""

	def __init__(self, workspace: str, slug: str, pr: int | None):
		self.workspace, self.slug, self.pr = workspace, slug, pr
		self.ws: Workspace | None = None
		self.profile: RepoProfile | None = None
		self.apps: list[build.AppRef] = []
		self.run: Run | None = None
		self.tree: Path | None = None
		self.rungs: dict[str, str] = {}
		self.attempts: list[SeedAttempt] = []

	@property
	def run_id(self) -> str:
		return self.run.id

	def with_db(self) -> list[build.AppRef]:
		return [a for a in self.apps if a.cfg.db]


def target(a: build.AppRef) -> str:
	return f"{a.short}.{a.name}"


def at(a: build.AppRef, field: str = "") -> str:
	return f"apps.{a.name}" + (f".{field}" if field else "")


def ok(detail: str) -> Outcome:
	return Outcome(Status.ok, detail)


# Steps, in the order they run. Each returns an Outcome or raises Fail.


def check_config(s: Smoke) -> Outcome:
	with blame(None, "Correct the file and field this names, then validate again."):
		s.ws = load_workspace(s.workspace)
		s.profile = s.ws.repo(s.slug)
	s.apps = [build.AppRef(s.slug, s.profile, name, cfg) for name, cfg in s.profile.config.apps.items()]
	unconfirmed = [p for p, e in s.profile.lock.fields.items() if e.status not in ("confirmed", "default")]
	return ok(f"{len(s.apps)} app(s): {', '.join(a.name for a in s.apps)}; {len(unconfirmed)} field(s) not yet confirmed by a person")


def check_adapters(s: Smoke) -> Outcome:
	lines = []
	for a in s.apps:
		for name in a.cfg.adapters:
			with blame(at(a, "adapters"), f"Name an installed adapter for {a.name}, or use manual with a routes file."):
				adapter = base.get(name)
			lines.append(f"{a.name}: {adapter.id} ({', '.join(sorted(adapter.capabilities))})")
	bare = [a for a in s.apps if not a.cfg.adapters and a.cfg.role.serves]
	if bare:
		return Outcome(Status.warn, f"{bare[0].name} names no adapter, so gate_check and the UX grid cannot list its routes", at(bare[0], "adapters"),
			"Add an adapter for its framework, or manual with a routes file.")
	return ok("; ".join(lines))


def _base_run(s: Smoke) -> Run:
	"""A run of the base branch tip, for a smoke run with no PR. It is PR number 0, with the same commit on both sides."""
	branch = s.profile.config.base_branch.default
	mirror = worktrees.fetch(s.slug, s.profile.clone, {f"refs/heads/{branch}": f"base/{branch}"})
	sha = worktrees.git("rev-parse", f"refs/gk/base/{branch}", cwd=mirror)
	state = PrState(repo=s.slug, number=0, head_sha=sha, base_sha=sha, head_ref=branch, base_ref=branch, author="")
	return registry.create(s.ws.name, runs.base_key(s.ws, [PrRef(repo=s.slug, number=0)]), [state])


def create_run(s: Smoke) -> Outcome:
	if s.pr is None:
		with blame("base_branch.default", "Name the branch PRs merge into, as it is spelled on the remote."):
			s.run = _base_run(s)
	else:
		s.run = registry.get(need(tools_runs.run_create(s.workspace, [tools_runs.PrInput(repo=s.slug, number=s.pr)])).data["run"])
	s.tree = build.prepare(s.run, s.ws, "head")[s.slug]
	what = f"PR #{s.pr} head" if s.pr else f"{s.run.prs[0].base_ref} tip"
	return ok(f"run {s.run.id}: {what} {s.run.prs[0].head_sha[:12]}, ports {s.run.ports.start}-{s.run.ports.stop - 1}")


def build_db(s: Smoke) -> Outcome:
	if not s.with_db():
		return Outcome(Status.skip, "no app has a db")
	lines = []
	for a in s.with_db():
		with blame(at(a, "services"), f"Use the image the repo's CI runs {a.cfg.db.service} with, and check Docker is running."):
			services.ensure(s.run, s.ws, s.slug, a.name)
		with blame(at(a, "db.extensions"), "List only extensions the image ships, or pick an image that has them."):
			need(tools_db.db_build(s.run_id, s.slug, app=a.name))
		with blame(at(a, "db.migrate"), "Make the migrate command build the schema from an empty database. The log above shows where it stopped."):
			out = need(tools_db.db_migrate(s.run_id, s.slug, checkout=str(s.tree), app=a.name))
		lines.append(f"{a.name}: {out.summary}")
	return ok("; ".join(lines))


def _rows(s: Smoke, a: build.AppRef) -> int:
	t = tools_db.Target(s.run_id, s.slug, a.name)
	return sum(t.pg.counts(t.name("main")).values())


def _reset(s: Smoke, a: build.AppRef) -> None:
	"""Servers stopped and the app's DB dropped and migrated again, so a rung starts from the same empty schema."""
	build.down(s.run, s.ws, "head.")
	need(tools_db.db_drop(s.run_id, s.slug, "main", app=a.name))
	need(tools_db.db_build(s.run_id, s.slug, app=a.name))
	need(tools_db.db_migrate(s.run_id, s.slug, checkout=str(s.tree), app=a.name))


def _configured(s: Smoke, a: build.AppRef) -> None:
	need(tools_db.seed(s.run_id, s.slug, checkout=str(s.tree), app=a.name))


def _signup(s: Smoke, a: build.AppRef) -> None:
	"""Rung 3: the servers come up on the empty schema, and each actor signs up as anon through http_as."""
	form = a.cfg.db.seed.signup
	if not a.cfg.actors:
		raise Refused(RefusalCode.not_configured, f"{at(a, 'db.seed.signup')} needs {at(a, 'actors.roles')} to sign up")
	need(tools_build.build_up(s.run_id))
	password = secrets.actor_password(s.run, s.ws, a.cfg)
	for role, actor in a.cfg.actors.roles.items():
		body = secrets.folder(s.run) / f"signup-{role}.json"
		secrets.write_private(body, json.dumps({form.user_field: actor.login, form.password_field: password, **form.extra}))
		try:
			out = need(tools_http.http_as(s.run_id, "anon", form.method, form.path, target=target(a), body_file=str(body)))
		finally:
			body.unlink()
		if out.data["status"] >= 400:
			raise Refused(RefusalCode.command_failed, f"sign-up of {role} with {form.method} {form.path} got {out.data['status']}")


def drafted(a: build.AppRef) -> Path:
	return a.profile.profile_dir / DRAFTED


def _drafted(s: Smoke, a: build.AppRef) -> None:
	"""Rung 4: the drafted SQL, applied in one transaction the way the sql strategy applies a file."""
	cfg = a.profile.config
	app = a.cfg.model_copy(update={"db": a.cfg.db.model_copy(update={"seed": Seed(strategy="sql", path=str(drafted(a)))})})
	profile = a.profile.model_copy(update={"config": cfg.model_copy(update={"apps": {**cfg.apps, a.name: app}})})
	t = tools_db.Target(s.run_id, s.slug, a.name)
	dbops.seed(t.pg, t.ws, profile, a.name, s.tree, t.name("main"))


def _ladder(a: build.AppRef) -> list[tuple[str, Callable[[Smoke, build.AppRef], None]]]:
	rungs = [(f"configured ({a.cfg.db.seed.strategy})", _configured)]
	if a.cfg.db.seed.signup:
		rungs.append(("rung 3 (sign-up)", _signup))
	if drafted(a).is_file():
		rungs.append(("rung 4 (drafted SQL)", _drafted))
	return rungs


def _seed_app(s: Smoke, a: build.AppRef) -> str:
	"""Climb the ladder until a rung leaves rows. Returns the rung, after copying the seeded DB for scratch servers."""
	for i, (rung, run_rung) in enumerate(_ladder(a)):
		try:
			if i:
				_reset(s, a)
			run_rung(s, a)
			rows = _rows(s, a)
			if not rows:
				raise Refused(RefusalCode.command_failed, "it ran, and every table is still empty")
		except Refused as exc:
			s.attempts.append(SeedAttempt(app=a.name, rung=rung, ok=False, detail=exc.refusal.reason[-TAIL:]))
			continue
		s.attempts.append(SeedAttempt(app=a.name, rung=rung, ok=True, detail=f"{rows} rows"))
		build.down(s.run, s.ws, "head.")
		t = tools_db.Target(s.run_id, s.slug, a.name)
		dbops.clone(t.pg, t.name("main"), build.template(s.run, "main"), force=False)
		return rung
	tried = "; ".join(f"{x.rung}: {x.detail}" for x in s.attempts if x.app == a.name)
	raise Fail(at(a, "db.seed"), f"no seed rung left rows. {tried}",
		f"Fix the seed command so it fills the schema. With no seed command, add {at(a, 'db.seed.signup')} when the app has public sign-up "
		f"(rung 3), or draft {drafted(a)} from the schema and have a person review it line by line (rung 4).")


def seed(s: Smoke) -> Outcome:
	if not s.with_db():
		return Outcome(Status.skip, "no app has a db")
	for a in s.with_db():
		s.rungs[a.name] = _seed_app(s, a)
	lower = {name: rung for name, rung in s.rungs.items() if not rung.startswith("configured")}
	detail = "; ".join(f"{name}: {rung}, {next(x.detail for x in s.attempts if x.app == name and x.ok)}" for name, rung in s.rungs.items())
	if not lower:
		return ok(detail)
	name, rung = next(iter(lower.items()))
	a = next(a for a in s.apps if a.name == name)
	failed = next(x.detail for x in s.attempts if x.app == name and not x.ok)
	if rung.startswith("rung 4"):
		fix = (f"The configured seed failed ({failed}). Rung 4 seeded from {drafted(a)}, which is inferred: a person must review it line "
			f"by line. Then set {at(a, 'db.seed')} to strategy sql with path ${{PROFILE_DIR}}/{DRAFTED}, or fix the seed command.")
	else:
		fix = (f"The configured seed failed ({failed}). Sign-up seeding worked, but a review seeds before its servers start and cannot use "
			f"it. Fix the seed command, or point {at(a, 'db.seed')} at reviewed SQL.")
	return Outcome(Status.warn, detail, at(a, "db.seed"), fix)


def _build_failure(reason: str) -> Fail:
	if m := BUILD_STEP.match(reason):
		field = f"build.prebuild[{m['i']}]" if m["i"] else f"build.{m['step']}"
		return Fail(f"apps.{m['app']}.{field}", reason, "Make this command run clean in a fresh checkout. Its log above shows where it stopped.")
	if m := PROC.match(reason):
		if m["how"] == "exited":
			return Fail(f"apps.{m['app']}.build.processes.{m['proc']}.cmd", reason, "The server exited on start. It must stay up and listen on ${PORT}.")
		return Fail(f"apps.{m['app']}.build.processes.{m['proc']}.health_path", reason,
			"The server started, but this path did not answer below 400. Name a path that answers without a login.")
	return Fail(None, reason, "Correct what this names, then validate again.")


def build_and_start(s: Smoke) -> Outcome:
	out = tools_build.build_up(s.run_id)
	if not out.ok:
		raise _build_failure(out.summary)
	return ok("; ".join(f"{name} {'up at ' + a['url'] if a['url'] else 'built'}, {a['seconds']}" for name, a in out.data["apps"].items()))


def _health_field(name: str) -> tuple[str, str]:
	"""The field behind a failing health line, and what to do about it."""
	app = name.removeprefix("proc-head.").split(".")[1] if name.startswith("proc-") else name.split(".")[1]
	if name.startswith("proc-"):
		proc = name.split(".")[-1]
		return f"apps.{app}.build.processes.{proc}.health_path", "The server stopped answering its health path. Its log shows why."
	if name.endswith(".built"):
		return f"apps.{app}.build.build", "The library's build did not finish at the head. Its log in the run folder shows where it stopped."
	if "probe-" in name:
		return f"apps.{app}.db.probes", "The probe SQL and the seed disagree. Fix the probe's expect, its SQL file, or what the seed creates."
	if name.endswith("db-read-only"):
		why = "A migration that grants writes to PUBLIC, row security, or an empty seed causes this."
		return f"apps.{app}.db.migrate", f"The read-only helper role must read every row and write none. {why}"
	return f"apps.{app}.db.migrate", "The run database is missing. Run the migrate command by hand on an empty database to see why."


def health(s: Smoke) -> Outcome:
	out = need(tools_db.health(s.run_id))
	if out.data["pass"]:
		return ok(out.summary)
	bad = next(c for c in out.data["checks"] if not c["ok"])
	field, fix = _health_field(bad["name"])
	raise Fail(field, f"{bad['name']}: {bad['detail']}", fix)


def _login_failure(a: build.AppRef, role: str, reason: str) -> Fail:
	m = LOGIN_STATUS.match(reason)
	status = int(m[1]) if m else None
	if status in (404, 405):
		return Fail(at(a, "auth.login.path"), reason, "The login path does not exist on the server. Name the path its login form posts to.")
	if "set no cookie" in reason:
		return Fail(at(a, "auth.kind"), reason, "Login answered without a cookie. If it returns a token, set auth.kind to bearer and auth.token_from.")
	if "returned no token" in reason:
		return Fail(at(a, "auth.token_from"), reason, "Login answered, but not with a token where auth.token_from looks. Name where the token is.")
	if status and status < 500:
		source = a.cfg.auth.password
		return Fail(at(a, f"actors.roles.{role}.login"), reason,
			f"The app refused this login. Check the seed creates it with the password auth.password names ({source}), and that "
			f"{at(a, 'auth.login')} user_field, password_field and body match the login form.")
	return Fail(at(a, "auth.login"), reason, "Login failed on the server side. The server's log in the run folder shows why.")


def login(s: Smoke) -> Outcome:
	apps = [a for a in s.apps if a.cfg.actors and a.cfg.auth and a.cfg.auth.kind != "none"]
	if not apps:
		return Outcome(Status.skip, "no app has auth and actors")
	seen = []
	for a in apps:
		probe = a.cfg.build.processes[a.main].health_path or "/"
		control = a.cfg.gates.control if a.cfg.gates else None
		for role, actor in a.cfg.actors.roles.items():
			refused = actor.expect.get("any")
			path = control.path if refused is not None and control else probe
			out = tools_http.http_as(s.run_id, role, "GET", path, target=target(a))
			if not out.ok:
				m = LOGIN_STATUS.match(out.summary)
				if refused is not None and m and int(m[1]) == refused:
					seen.append(f"{role} refused at login with {refused}")
					continue
				raise _login_failure(a, role, out.summary)
			status = out.data["status"]
			if refused is not None and status != refused:
				raise Fail(at(a, f"actors.roles.{role}.expect"), f"{role} logged in and got {status} on GET {path}, not {refused}",
					"Seed this actor in the state the app refuses (for example suspended), or correct what it expects.")
			if refused is None and status in (401, 403):
				raise Fail(at(a, "auth.kind"), f"{role} logged in, then got {status} on GET {path}",
					"Login worked but the session was not accepted. Check auth.kind and auth.token_from match how the app reads a session.")
			seen.append(f"{role} {status}")
	return ok(", ".join(seen))


def _flag_candidates(s: Smoke, a: build.AppRef) -> list[str]:
	env = procenv.build(s.ws, a.profile, a.name, procenv.static_ctx(a.profile, s.tree, a.name), strict=False)
	return sorted(k for k in env if GATE_FLAG.search(k))


def gate(s: Smoke) -> Outcome:
	apps = [a for a in s.apps if a.cfg.gates and a.cfg.gates.control]
	if not apps:
		return Outcome(Status.skip, "no app has gates.control")
	seen = []
	for a in apps:
		c, free = a.cfg.gates.control, a.cfg.actors.free_actor
		status = need(tools_http.http_as(s.run_id, free, c.method, c.path, target=target(a))).data["status"]
		if status == c.free_actor_status:
			seen.append(f"{a.name}: {c.method} {c.path} refused {free} with {status}")
			continue
		scratch = None
		if status < 400 and a.cfg.scratch.env_set:
			need(tools_build.scratch_up(s.run_id, s.slug, "gate", env_set=True, app=a.name))
			scratch = need(tools_http.http_as(s.run_id, free, c.method, c.path, target="scratch:gate")).data["status"]
			if scratch == c.free_actor_status:
				seen.append(f"{a.name}: the gate is on only with scratch.env_set; {c.method} {c.path} refused {free} with {scratch} there")
				continue
		problem = f"the control {c.method} {c.path} gave {free} {status}" + (f", and {scratch} on a scratch server with scratch.env_set" if scratch else "")
		if status >= 400 and status not in (401, 404, 405):
			raise Fail(at(a, "gates.control.free_actor_status"), f"{problem}, not {c.free_actor_status}",
				f"The app refuses {free} here, with a different status. If {status} is its no-plan refusal, set free_actor_status to {status}.")
		if status >= 400:
			raise Fail(at(a, "gates.control.path"), f"{problem}, not {c.free_actor_status}",
				f"{c.method} {c.path} is not a route {free} can reach. Name a route the plan gate guards, as the free actor sees it.")
		flags = _flag_candidates(s, a)
		raise Fail(at(a, "scratch.env_set"), f"{problem}, not {c.free_actor_status}: the gate is off in this environment",
			f"Set the flag that switches the gate on in {at(a, 'scratch.env_set')}"
			+ (f" (candidates in its env: {', '.join(flags)})" if flags else "")
			+ f". If {c.path} is not plan-gated, change {at(a, 'gates.control')}.")
	return ok("; ".join(seen))


def routes(s: Smoke) -> Outcome:
	apps = [a for a in s.apps if a.cfg.role == Role.backend and a.cfg.gates]
	if not apps:
		return Outcome(Status.skip, "no backend app has gates")
	seen = []
	for a in apps:
		try:
			adapter = gates.routes_adapter(a)
			listed = gates.listing(a, s.ws, adapter, s.tree, a.cfg.gates.classes)
		except Refused as exc:
			return Outcome(Status.warn, exc.refusal.reason[-TAIL:], at(a, "adapters"),
				f"gate_check cannot list {a.name}'s routes, so it is unavailable. Fix {at(a, 'entry')} or the adapter, or use manual with a routes file.")
		counts = Counter(c for r in listed for c in r.gates)
		if not counts:
			return Outcome(Status.warn, f"{len(listed)} routes via {adapter.id}, and none matched a gate class", at(a, "gates.classes"),
				"Name the dependencies the app's gated routes use, so gate_check can tell gated routes from open ones.")
		seen.append(f"{a.name}: {len(listed)} routes via {adapter.id}; " + ", ".join(f"{c} {n}" for c, n in sorted(counts.items())))
	return ok("; ".join(seen))


def teardown(s: Smoke) -> Outcome:
	if s.run is None:
		return Outcome(Status.skip, "no run was created")
	out = need(tools_teardown.run_teardown(s.run_id))
	if not out.data["ok"]:
		left = [name for name, passed in out.data["checks"].items() if not passed]
		raise Fail(None, f"teardown left: {', '.join(left)}", f"Call run_teardown {s.run_id} again, then gc.")
	return ok(out.summary)


STEPS: list[tuple[str, Callable[[Smoke], Outcome]]] = [
	("config", check_config),
	("adapters", check_adapters),
	("run", create_run),
	("db", build_db),
	("seed", seed),
	("build", build_and_start),
	("health", health),
	("login", login),
	("gate", gate),
	("routes", routes),
]


def _step(n: int, name: str, fn: Callable[[Smoke], Outcome], s: Smoke) -> Step:
	start = time.monotonic()
	try:
		out = fn(s)
	except Fail as exc:
		out = exc.outcome
	except Refused as exc:
		out = Outcome(Status.fail, exc.refusal.reason, None, "Correct what this names, then validate again.")
	except Exception as exc:  # noqa: BLE001 - one broken step must still give a report and a teardown
		out = Outcome(Status.fail, f"{type(exc).__name__}: {exc}", None, "This looks like a gatekeeper or machine problem, not a profile field.")
	return Step(n=n, name=name, status=out.status, detail=out.detail, field=out.field, fix=out.fix, seconds=round(time.monotonic() - start, 1))


def validate(workspace: str, slug: str, pr: int | None) -> tuple[Report, Artifact]:
	"""Run every step until one fails, then always tear down. Writes the report to the setup folder."""
	s = Smoke(workspace, slug, pr)
	steps: list[Step] = []
	failed = False
	try:
		for n, (name, fn) in enumerate(STEPS, 1):
			step = Step(n=n, name=name, status=Status.skip, detail="not run: an earlier step failed") if failed else _step(n, name, fn, s)
			failed = failed or step.status == Status.fail
			steps.append(step)
	finally:
		steps.append(_step(len(STEPS) + 1, "teardown", teardown, s))
	report = Report(workspace=workspace, repo=slug, pr=pr, run=s.run.id if s.run else None, passed=not any(x.status == Status.fail for x in steps),
		seed_rungs=s.rungs, seed_attempts=s.attempts, steps=steps)
	hide = secrets.known(s.run, s.ws) if s.run and s.ws else []
	art = artifacts.write(settings.home() / "setup" / f"validate-{slug.replace('/', '__')}.json", report.model_dump_json(indent=1), hide)
	return report, art
