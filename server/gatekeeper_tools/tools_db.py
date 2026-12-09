"""Tools for a run's databases, seed, and health."""

from pathlib import Path

from gatekeeper_tools import artifacts, build, registry, runners, secrets, services, worktrees
from gatekeeper_tools import db as dbops
from gatekeeper_tools import health as checks
from gatekeeper_tools.app import mcp, refusing
from gatekeeper_tools.config import App, Workspace, load_workspace
from gatekeeper_tools.model import ACTIVE, DbName, RefusalCode, Refused, Run, RunState, ToolResult

HEALTH_STATES = (RunState.built, RunState.healthy, RunState.helpers)
MAX_ROWS = 5000
MAX_SECONDS = 600


class Target:
	"""One app's database in a run: the run, its workspace, the app's config, and a live Postgres."""

	def __init__(self, run_id: str, repo: str, app: str | None):
		self.run: Run = registry.require(run_id, *ACTIVE)
		if repo not in build.repos(self.run):
			raise Refused(RefusalCode.bad_input, f"{repo} is not in run {run_id}")
		self.ws: Workspace = load_workspace(self.run.workspace)
		self.repo = repo
		self.profile = self.ws.repo(repo)
		apps = {name: a for name, a in self.profile.config.apps.items() if a.db}
		if app is None and len(apps) == 1:
			app = next(iter(apps))
		if app not in apps:
			raise Refused(RefusalCode.not_configured, f"{repo} app {app!r} has no db. Apps with one: {sorted(apps)}")
		self.app_name: str = app
		self.app: App = apps[app]
		handles = services.ensure(self.run, self.ws, repo, app)
		self.pg = dbops.Pg(self.run, handles[self.app.db.service])

	def name(self, suffix: str) -> DbName:
		return self.run.db(suffix)

	def checkout(self, path: str | None) -> Path:
		root = Path(path) if path else self.profile.clone
		if not (root / ".git").exists():
			raise Refused(RefusalCode.bad_input, f"{root} is not a git checkout")
		return root

	def log(self, what: str, db: DbName) -> Path:
		return self.run.folder / "logs" / f"{what}-{db}.log"


@mcp.tool()
@refusing
def db_build(run: str, repo: str, suffix: str = "main", app: str | None = None) -> ToolResult:
	"""Create a run database with the app's extensions and the read-only helper role. Safe to call again."""
	t = Target(run, repo, app)
	db = t.name(suffix)
	created = dbops.build(t.pg, db, t.app.db.extensions)
	return ToolResult(ok=True, summary=f"{db} {'created' if created else 'already there'}", data={"db": db, "port": t.pg.handle.port})


@mcp.tool()
@refusing
def db_migrate(run: str, repo: str, checkout: str | None = None, suffix: str = "main", app: str | None = None) -> ToolResult:
	"""Run the app's migrate command against a run database. The command gets PG* env and ${RUN_DB} / ${DB_URL}."""
	t = Target(run, repo, app)
	db = t.name(suffix)
	if not t.pg.exists(db):
		raise Refused(RefusalCode.not_found, f"no database {db}. Run db_build first.")
	took = dbops.migrate(t.pg, t.ws, t.profile, t.app_name, t.checkout(checkout), db)
	counts = t.pg.counts(db)
	return ToolResult(ok=True, summary=f"migrated {db} in {took:.0f} s: {len(counts)} tables", data={"db": db, "seconds": round(took, 1), "tables": len(counts)})


@mcp.tool()
@refusing
def seed(run: str, repo: str, checkout: str | None = None, suffix: str = "main", app: str | None = None) -> ToolResult:
	"""Seed a run database with the app's seed strategy. Returns row counts and the actor logins, never passwords."""
	t = Target(run, repo, app)
	db = t.name(suffix)
	if not t.pg.exists(db):
		raise Refused(RefusalCode.not_found, f"no database {db}. Run db_build and db_migrate first.")
	took = dbops.seed(t.pg, t.ws, t.profile, t.app_name, t.checkout(checkout), db)
	counts = t.pg.counts(db)
	actors = {role: a.login for role, a in t.app.actors.roles.items()} if t.app.actors else {}
	filled = {k: v for k, v in sorted(counts.items(), key=lambda kv: -kv[1]) if v}
	return ToolResult(
		ok=True,
		summary=f"seeded {db} in {took:.0f} s: {sum(counts.values())} rows in {len(filled)} tables",
		data={"db": db, "seconds": round(took, 1), "counts": dict(list(filled.items())[:25]), "actors": actors},
	)


@mcp.tool()
@refusing
def db_dump(run: str, repo: str, suffix: str = "main", app: str | None = None) -> ToolResult:
	"""Dump a run database to a file in the run folder, for db_restore."""
	t = Target(run, repo, app)
	art = dbops.dump(t.pg, t.name(suffix))
	return ToolResult(ok=True, summary=f"dumped {t.name(suffix)}, {art.bytes} bytes", artifacts=[art])


@mcp.tool()
@refusing
def db_restore(run: str, repo: str, source: str, suffix: str = "main", force: bool = False, app: str | None = None) -> ToolResult:
	"""Replace a run database with a dump. Open connections refuse with their holders named, unless force."""
	t = Target(run, repo, app)
	db = t.name(suffix)
	counts = dbops.restore(t.pg, db, Path(source), force)
	return ToolResult(ok=True, summary=f"restored {db}: {len(counts)} tables, {sum(counts.values())} rows", data={"db": db})


@mcp.tool()
@refusing
def db_clone(run: str, repo: str, source: str, target: str, force: bool = False, app: str | None = None) -> ToolResult:
	"""Copy one run database to another, e.g. a scratch DB for a helper that writes. Both are suffixes in the run's prefix."""
	t = Target(run, repo, app)
	dbops.clone(t.pg, t.name(source), t.name(target), force)
	return ToolResult(ok=True, summary=f"cloned {t.name(source)} to {t.name(target)}", data={"db": t.name(target)})


@mcp.tool()
@refusing
def db_drop(run: str, repo: str, suffix: str, app: str | None = None) -> ToolResult:
	"""Drop a run database, closing its connections. Only names in the run's prefix can be expressed."""
	t = Target(run, repo, app)
	db = t.name(suffix)
	existed = dbops.drop(t.pg, db)
	return ToolResult(ok=True, summary=f"{db} {'dropped' if existed else 'was not there'}", data={"db": db})


@mcp.tool()
@refusing
def db_query(run: str, repo: str, sql: str, suffix: str = "main", max_rows: int = 200, timeout: int = 60, app: str | None = None) -> ToolResult:
	"""Run one read-only SQL statement on a run database as the helper role gk_<run8>_ro, and write the rows to a CSV file.

	The role may only read, and the statement runs in a read-only transaction that is rolled back, so a write refuses
	read_only with its SQLSTATE (42501 or 25006). A SELECT, WITH, VALUES or TABLE statement returns at most max_rows rows
	(up to 5000) and says when more were cut. EXPLAIN, and EXPLAIN ANALYZE of a read, run as they are. suffix picks the
	database, e.g. main or scratch_<tag>. The statement and its result are saved in the run folder, so a finding can cite them.
	"""
	if not 1 <= max_rows <= MAX_ROWS or not 1 <= timeout <= MAX_SECONDS:
		raise Refused(RefusalCode.bad_input, f"max_rows must be 1 to {MAX_ROWS} and timeout 1 to {MAX_SECONDS} seconds")
	t = Target(run, repo, app)
	db = t.name(suffix)
	if not t.pg.exists(db):
		raise Refused(RefusalCode.not_found, f"no database {db}")
	text, count, cut = dbops.query(t.pg, db, sql, max_rows, timeout)
	out = runners.folder(t.run, "sql", suffix)
	hide = secrets.known(t.run, t.ws)
	result = artifacts.write(out / "result.csv", text, hide)
	statement = artifacts.write(out / "query.sql", sql, hide)
	summary = f"{count} row(s) from {db} as {t.pg.ro}" + (f", cut at max_rows {max_rows}" if cut else "")
	return ToolResult(ok=True, summary=summary, data={"db": db, "rows": count, "truncated": cut}, artifacts=[result, statement])


@mcp.tool()
@refusing
def health(run: str, checkouts: dict[str, str] | None = None) -> ToolResult:
	"""Check a built run before helpers start. Every line must pass; a passing run moves from built to healthy.

	A library app starts no process, so its line is its build: build_up finished at the run's head.
	"""
	current = registry.require(run, *HEALTH_STATES)
	ws = load_workspace(current.workspace)
	results: list[checks.Check] = []
	for a in build.apps(ws, current):
		if not a.cfg.role.serves:
			results.append(checks.built(build.built_marker(current, a, "head"), build.sha_of(current, a.slug, "head"), f"{a.short}.{a.name}."))
		if not a.cfg.db:
			continue
		t = Target(run, a.slug, a.name)
		head_tree = worktrees.path(current, a.short, "head")
		root = t.checkout((checkouts or {}).get(a.slug) or (str(head_tree) if head_tree.exists() else None))
		ctx, _ = dbops.command_env(t.pg, t.ws, t.profile, a.name, root, t.name("main"))
		results += checks.database(t.pg, t.name("main"), a.cfg.db, ctx, f"{a.short}.{a.name}.")
	paths = {f"{a.short}.{a.name}.{proc}": cfg.health_path for a in build.apps(ws, current) for proc, cfg in a.cfg.build.processes.items()}
	results += checks.processes(registry.procs(run), paths)
	passed = all(c.ok for c in results)
	if passed and current.state == RunState.built:
		registry.advance(run, RunState.healthy)
	failed = [c for c in results if not c.ok]
	summary = f"PASS {len(results)} checks" if passed else "FAIL " + "; ".join(f"{c.name}: {c.detail}" for c in failed)
	return ToolResult(ok=True, summary=summary, data={"pass": passed, "checks": [c.model_dump() for c in results]})

