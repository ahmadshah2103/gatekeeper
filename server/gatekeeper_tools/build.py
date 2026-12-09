"""Bringing a run side up: worktrees, services, databases, installs and builds, then the app processes.

A side is `head` or `base`. Backends come up before frontends, so a frontend's ${URL:<repo>} is known when it builds.
Each step checks what is already there, so calling up() again converges instead of starting a second copy.

A PR app whose config names a backend outside the run through ${URL:...} gets that backend as a companion, when its repo
lists the backend's repo in `pairs_with`. A companion is built at its base branch tip, pinned the first time the run
prepares, on both sides. It is built and served like a PR app but is not reviewed: runners never pick it.
"""

import fcntl
import json
import os
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from gatekeeper_tools import db as dbops
from gatekeeper_tools import procenv, procs, registry, secrets, services, settings, worktrees
from gatekeeper_tools.config import App, RepoProfile, Role, Workspace, url_args
from gatekeeper_tools.model import DbName, RefusalCode, Refused, Run

DB_SUFFIX = {"head": "main", "base": "base"}


@dataclass(frozen=True)
class AppRef:
	slug: str
	profile: RepoProfile
	name: str
	cfg: App
	companion: bool = False

	@property
	def short(self) -> str:
		return self.profile.config.name

	@property
	def main(self) -> str | None:
		"""The process that serves the app's URL: the first with a health path, else the first. None for a library."""
		processes = self.cfg.build.processes
		return next((p for p, cfg in processes.items() if cfg.health_path), next(iter(processes), None))

	@property
	def names(self) -> set[str]:
		"""What a tool's target may call the app: `<short>.<app>`, or `<short>` alone for a repo's one app."""
		return {f"{self.short}.{self.name}"} | ({self.short} if len(self.profile.config.apps) == 1 else set())

	def kind(self, side: str, proc: str) -> str:
		return f"{side}.{self.short}.{self.name}.{proc}"


def require_server(refs: list[AppRef], name: str | None = None) -> None:
	"""For a tool that reaches a live server: refuse no_server when the app called name is a library, or, when name calls
	no app, when no app in refs serves."""
	picked = [a for a in refs if name in a.names] or refs
	if picked and not any(a.cfg.role.serves for a in picked):
		libraries = ", ".join(f"{a.short}.{a.name}" for a in picked)
		raise Refused(RefusalCode.no_server, f"{libraries} is a library app: it builds and starts no server, so this tool has nothing "
			"to reach. Review it with run_tests, run_scratch_test, run_hypothesis, run_semgrep and run_tlc.")


def apps(ws: Workspace, run: Run) -> list[AppRef]:
	"""Every app the run builds: each PR repo's apps, then the companions pinned so far. Backends first."""
	refs = [AppRef(p.repo, ws.repo(p.repo), name, cfg) for p in run.prs for name, cfg in ws.repo(p.repo).config.apps.items()]
	refs += [AppRef(slug, ws.repo(slug), name, ws.repo(slug).config.apps[name], True) for slug, pin in companions(run).items() for name in pin["apps"]]
	return sorted(refs, key=lambda a: (a.cfg.role != "backend", a.slug, a.name))


def repos(run: Run) -> list[str]:
	"""The repos the run builds: its PR repos and its companions."""
	return [p.repo for p in run.prs] + sorted(companions(run))


def _companions_file(run: Run) -> Path:
	return run.folder / "state" / "companions.json"


def companions(run: Run) -> dict[str, dict]:
	"""Pinned companions by repo: the base branch, its tip SHA, and the apps built from it."""
	path = _companions_file(run)
	return json.loads(path.read_text()) if path.is_file() else {}


def companion_apps(ws: Workspace, run: Run) -> dict[str, list[str]]:
	"""The backends outside the run that the run's PR apps reach through ${URL:...}, by repo. Refuses one it cannot build."""
	in_run = {p.repo for p in run.prs}
	by_name = {profile.config.name: slug for slug, profile in ws.repos.items()}
	found: dict[str, list[str]] = {}
	for repo in in_run:
		config = ws.repo(repo).config
		for arg in url_args(config):
			short, _, name = arg.partition(".")
			slug = by_name[short]
			if slug in in_run:
				continue
			apps = ws.repo(slug).config.apps
			name = name or next(iter(apps))
			if slug not in {pair.repo for pair in config.pairs_with} or apps[name].role != Role.backend:
				raise Refused(RefusalCode.not_configured, f"{repo} needs ${{URL:{arg}}}, and {slug} has no PR in run {run.id}. Only a backend "
					f"that {repo} lists in pairs_with is built for it, at its base branch tip. Add the pairing, or put that PR in the run.")
			found.setdefault(slug, [])
			if name not in found[slug]:
				found[slug].append(name)
	return found


def pin_companions(run: Run, ws: Workspace) -> dict[str, dict]:
	"""Fetch each companion's base branch and pin its tip, once per run, so every later build uses the same commit."""
	pinned = companions(run)
	new = {slug: names for slug, names in companion_apps(ws, run).items() if slug not in pinned}
	for slug, names in new.items():
		profile = ws.repo(slug)
		branch = profile.config.base_branch.default
		mirror = worktrees.fetch(slug, profile.clone, {f"refs/heads/{branch}": f"base/{branch}"})
		pinned[slug] = {"branch": branch, "sha": worktrees.git("rev-parse", f"refs/gk/base/{branch}", cwd=mirror), "apps": names}
	if new:
		path = _companions_file(run)
		path.parent.mkdir(parents=True, exist_ok=True)
		tmp = path.with_suffix(".tmp")
		tmp.write_text(json.dumps(pinned, indent=1))
		tmp.replace(path)
	return pinned


def sha_of(run: Run, slug: str, side: str) -> str:
	if pin := companions(run).get(slug):
		return pin["sha"]
	if side == "head":
		return registry.seen_shas(run.id)[slug][-1]
	return next(p.base_sha for p in run.prs if p.repo == slug)


@contextmanager
def heavy(what: str):
	"""One of the machine's heavy slots, shared by every session. Refuses when all are busy instead of waiting."""
	locks = settings.home() / "locks"
	locks.mkdir(parents=True, exist_ok=True)
	held = []
	for i in range(settings.heavy_slots()):
		fd = open(locks / f"slot{i}", "a+")  # noqa: SIM115
		try:
			fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
		except BlockingIOError:
			fd.seek(0)
			held.append(f"slot {i}: {fd.read().strip()}")
			fd.close()
			continue
		fd.truncate(0)
		fd.write(f"pid {os.getpid()} {what}")
		fd.flush()
		try:
			yield
		finally:
			fd.truncate(0)
			fcntl.flock(fd, fcntl.LOCK_UN)
			fd.close()
		return
	raise Refused(RefusalCode.busy, f"all heavy slots are busy ({'; '.join(held)}). Do other work and call again in a few minutes.")


def prepare(run: Run, ws: Workspace, side: str) -> dict[str, Path]:
	"""Fetch each PR repo into its mirror and put its worktree at the side's commit, then each companion at its pinned tip.
	PR number 0 is a base branch run, with no pull ref."""
	trees = {}
	for pr in run.prs:
		profile = ws.repo(pr.repo)
		pull = {f"refs/pull/{pr.number}/head": f"pull/{pr.number}"} if pr.number else {}
		worktrees.fetch(pr.repo, profile.clone, pull | {f"refs/heads/{pr.base_ref}": f"base/{pr.base_ref}"})
		trees[pr.repo], _ = worktrees.checkout(run, pr.repo, profile.config.name, side, sha_of(run, pr.repo, side))
	for slug, pin in pin_companions(run, ws).items():
		trees[slug], _ = worktrees.checkout(run, slug, ws.repo(slug).config.name, side, pin["sha"])
	return trees


def _ports(run: Run, refs: list[AppRef], side: str, live: dict) -> dict[str, int]:
	taken = {row.port for row in procs.live(run.id).values() if row.port}
	ports = {}
	for a in refs:
		for proc in a.cfg.build.processes:
			kind = a.kind(side, proc)
			ports[kind] = live[kind].port if kind in live else procs.free_port(run, taken)
			taken.add(ports[kind])
	return ports


def _url_ctx(refs: list[AppRef], side: str, ports: dict[str, int]) -> dict[str, str]:
	ctx = {}
	for a in refs:
		if a.main:
			ctx |= dict.fromkeys((f"URL:{n}" for n in a.names), f"http://127.0.0.1:{ports[a.kind(side, a.main)]}")
	return ctx


def app_env(run: Run, ws: Workspace, a: AppRef, tree: Path, ctx: dict[str, str], db_suffix: str | None) -> tuple[dict[str, str], dict[str, str], dict]:
	"""Services up, the app's DB built and seeded if new, and the substitutions and env its commands get."""
	ctx = ctx | procenv.static_ctx(a.profile, tree, a.name) | {"RUN_SECRET": services.secret(run, "run_secret")}
	extra_env, steps = {}, {}
	if a.cfg.services:
		handles = services.ensure(run, ws, a.slug, a.name)
		ctx |= {f"SERVICE:{name}": f"127.0.0.1:{h.port}" for name, h in handles.items()}
		if a.cfg.db and db_suffix:
			pg = dbops.Pg(run, handles[a.cfg.db.service])
			db = run.db(db_suffix)
			if dbops.build(pg, db, a.cfg.db.extensions) or not pg.counts(db):
				steps["migrate"] = dbops.migrate(pg, ws, a.profile, a.name, tree, db)
				steps["seed"] = dbops.seed(pg, ws, a.profile, a.name, tree, db)
				dbops.clone(pg, db, template(run, db_suffix), force=False)
			db_ctx, extra_env = dbops.connection(pg, db)
			ctx |= db_ctx
	return ctx, extra_env, steps


def template(run: Run, db_suffix: str) -> DbName:
	"""A copy of a side's DB taken right after seeding, before any server connects. Scratch DBs are cloned from it."""
	return run.db(f"{db_suffix}_seeded")


def built_marker(run: Run, a: AppRef, side: str) -> Path:
	"""Holds the SHA the side's app was last built at. A library app's health is this file at the run's head."""
	return run.folder / "state" / f"{side}.{a.short}.{a.name}.built"


def up(run: Run, ws: Workspace, side: str) -> dict:
	"""Bring a side up and return, per app, its URL, worktree, step timings, and whether it was rebuilt."""
	reaped = procs.reap(run.id, secrets.known(run, ws))
	trees = prepare(run, ws, side)
	refs = apps(ws, run)
	live = procs.live(run.id)
	ports = _ports(run, refs, side, live)
	urls = _url_ctx(refs, side, ports)
	report = {"reaped": reaped, "apps": {}}
	for a in refs:
		tree, sha = trees[a.slug], sha_of(run, a.slug, side)
		app_dir = tree / a.cfg.dir
		ctx, extra_env, steps = app_env(run, ws, a, tree, urls, DB_SUFFIX[side])
		kinds = [a.kind(side, p) for p in a.cfg.build.processes]
		if kinds:
			ctx["PORT"] = str(ports[kinds[0]])
		env = procenv.build(ws, a.profile, a.name, ctx, strict=True) | extra_env
		marker = built_marker(run, a, side)
		rebuilt = not marker.exists() or marker.read_text() != sha
		hide = secrets.known(run, ws)
		if rebuilt:
			for kind in kinds:
				if kind in live:
					procs.stop(live.pop(kind), hide)
			steps |= _build_steps(run, a, side, app_dir, env, ctx, hide)
			marker.parent.mkdir(parents=True, exist_ok=True)
			marker.write_text(sha)
		for (proc, cfg), kind in zip(a.cfg.build.processes.items(), kinds, strict=True):
			if kind in live:
				continue
			proc_ctx = ctx | {"PORT": str(ports[kind])}
			row = procs.start(run, kind, procenv.substitute(cfg.cmd, proc_ctx, strict=True), cfg.shell, app_dir, env | {"PORT": str(ports[kind])}, ports[kind])
			steps[f"start {proc}"] = procs.wait_healthy(row, cfg.health_path, hide)
		report["apps"][f"{a.short}.{a.name}"] = {
			"url": urls.get(f"URL:{a.short}.{a.name}"), "tree": str(tree), "sha": sha, "rebuilt": rebuilt, "companion": a.companion,
			"seconds": {k: round(v, 1) for k, v in steps.items()},
		}
	return report


def _build_steps(run: Run, a: AppRef, side: str, app_dir: Path, env: dict[str, str], ctx: dict[str, str], hide: list[str]) -> dict[str, float]:
	commands = [("install", a.cfg.build.install), *[(f"prebuild{i}", c) for i, c in enumerate(a.cfg.build.prebuild)], ("build", a.cfg.build.build)]
	took = {}
	with heavy(f"{run.id} {side} {a.short}.{a.name}"):
		for step, command in commands:
			if not command:
				continue
			log = run.folder / "logs" / f"{side}.{a.short}.{a.name}.{step}.log"
			took[step] = dbops.run_command(procenv.substitute(command, ctx, strict=True), app_dir, env, log, f"{a.short}.{a.name} {step}", hide)
	return took


def down(run: Run, ws: Workspace, prefix: str = "") -> list[str]:
	"""Stop the run's processes whose kind starts with prefix. Returns their kinds."""
	stopped = []
	hide = secrets.known(run, ws)
	for row in registry.procs(run.id):
		if row.kind.startswith(prefix):
			procs.stop(row, hide)
			stopped.append(row.kind)
	return stopped

