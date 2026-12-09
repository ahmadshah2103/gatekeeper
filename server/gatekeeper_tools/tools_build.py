"""Tools that build a run's apps and start their servers."""

import re

from gatekeeper_tools import build, disk, procenv, procs, registry, secrets, services, worktrees
from gatekeeper_tools import db as dbops
from gatekeeper_tools.app import mcp, refusing
from gatekeeper_tools.config import load_workspace
from gatekeeper_tools.model import RefusalCode, Refused, RunState, ToolResult

BUILD_STATES = (RunState.created, RunState.prepped, RunState.built, RunState.healthy, RunState.helpers)
SCRATCH_STATES = (RunState.built, RunState.healthy, RunState.helpers)
SCRATCH_TAG = re.compile(r"^[a-z0-9]{1,12}$")
MAX_SCRATCH = 4


def _to_built(run_id: str) -> None:
	state = registry.get(run_id).state
	if state != RunState.prepped:
		registry.advance(run_id, RunState.prepped)
	registry.advance(run_id, RunState.built)


@mcp.tool()
@refusing
def build_up(run: str, side: str = "head") -> ToolResult:
	"""Build and start every app of the run's PRs at one side (head or base), on the run's ports. Safe to call again.

	A process that died is reaped and started again. The head side moves the run to built; then call health. A PR app that
	reaches a backend with no PR in the run, through ${URL:...}, gets the backend its repo pairs with, built at that backend's
	base branch tip and marked companion. A companion is served but never reviewed. A library app runs its install, prebuild
	and build steps and starts nothing, so its url is null.
	"""
	if side not in build.DB_SUFFIX:
		raise Refused(RefusalCode.bad_input, f"side must be one of {sorted(build.DB_SUFFIX)}")
	current = registry.require(run, *BUILD_STATES)
	disk.require_room(f"build_up {side}")
	report = build.up(current, load_workspace(current.workspace), side)
	if side == "head" and current.state in (RunState.created, RunState.prepped):
		_to_built(run)
	urls = ", ".join(f"{name} {a['url'] or 'built, no server (library)'}" + (" (paired backend at its base branch tip, not reviewed)" if a["companion"] else "") for name, a in report["apps"].items())
	return ToolResult(ok=True, summary=f"{side} up: {urls}", data=report)


@mcp.tool()
@refusing
def build_move(run: str) -> ToolResult:
	"""Move the head side to the heads recorded by the last head_check, rebuilding what moved. Health must pass again after."""
	current = registry.require(run, *BUILD_STATES)
	ws = load_workspace(current.workspace)
	moved = []
	for pr in current.prs:
		short = ws.repo(pr.repo).config.name
		tree = worktrees.path(current, short, "head")
		if not tree.exists():
			raise Refused(RefusalCode.bad_state, f"{pr.repo} has no head build yet. Call build_up first.")
		if worktrees.git("rev-parse", "HEAD", cwd=tree) != build.sha_of(current, pr.repo, "head"):
			moved.append(pr.repo)
	if not moved:
		return ToolResult(ok=True, summary="no head moved since the build", data={"moved": []})
	disk.require_room("build_move")
	for a in build.apps(ws, current):
		if a.slug in moved and a.cfg.db:
			pg = dbops.Pg(current, services.ensure(current, ws, a.slug, a.name)[a.cfg.db.service])
			build.down(current, ws, f"head.{a.short}.{a.name}.")
			dbops.drop(pg, current.db(build.DB_SUFFIX["head"]))
			dbops.drop(pg, build.template(current, build.DB_SUFFIX["head"]))
	if current.state not in (RunState.created, RunState.prepped):
		registry.advance(run, RunState.prepped)
	report = build.up(current, ws, "head")
	_to_built(run)
	return ToolResult(ok=True, summary=f"moved {', '.join(moved)}; call health again", data={"moved": moved, **report})


@mcp.tool()
@refusing
def scratch_up(run: str, repo: str, tag: str, env_set: bool = False, env_blank: bool = False, app: str | None = None) -> ToolResult:
	"""Start an extra backend at the head build with its own DB, cloned from the freshly seeded one.

	env_set and env_blank apply the app's scratch.env_set and scratch.env_blank from config, e.g. a gate switched on or vendor keys blanked.
	"""
	current = registry.require(run, *SCRATCH_STATES)
	if not SCRATCH_TAG.match(tag):
		raise Refused(RefusalCode.bad_input, f"tag must match {SCRATCH_TAG.pattern}")
	ws = load_workspace(current.workspace)
	build.require_server([a for a in build.apps(ws, current) if a.slug == repo and app in (None, a.name)])
	refs = [a for a in build.apps(ws, current) if a.slug == repo and a.cfg.db and (app is None or a.name == app)]
	if len(refs) != 1:
		raise Refused(RefusalCode.not_configured, f"{repo} needs exactly one app with a db here; pass app")
	a = refs[0]
	tags = {kind.split(".")[1] for kind in procs.live(run) if kind.startswith("scratch.")}
	if tag in tags:
		raise Refused(RefusalCode.busy, f"scratch {tag} is already up. Call scratch_down first.")
	if len(tags) >= MAX_SCRATCH:
		raise Refused(RefusalCode.busy, f"run {run} has {len(tags)} scratch servers, the most allowed. Stop one: {sorted(tags)}")
	tree = worktrees.path(current, a.short, "head")
	pg = dbops.Pg(current, services.ensure(current, ws, a.slug, a.name)[a.cfg.db.service])
	db = current.db(f"scratch_{tag}")
	dbops.clone(pg, build.template(current, build.DB_SUFFIX["head"]), db, force=True)
	ctx, extra_env, _ = build.app_env(current, ws, a, tree, {}, None)
	db_ctx, db_env = dbops.connection(pg, db)
	ctx |= db_ctx
	urls = {}
	hide = secrets.known(current, ws)
	taken = {row.port for row in procs.live(run).values() if row.port}
	for proc, cfg in a.cfg.build.processes.items():
		if not cfg.health_path:
			continue
		port = procs.free_port(current, taken)
		taken.add(port)
		proc_ctx = ctx | {"PORT": str(port)}
		env = procenv.build(ws, a.profile, a.name, proc_ctx, strict=True) | extra_env | db_env | {"PORT": str(port)}
		if env_set:
			env |= {k: procenv.substitute(v, proc_ctx) for k, v in a.cfg.scratch.env_set.items()}
		if env_blank:
			env |= dict.fromkeys(a.cfg.scratch.env_blank, "")
		kind = f"scratch.{tag}.{a.short}.{a.name}.{proc}"
		row = procs.start(current, kind, procenv.substitute(cfg.cmd, proc_ctx, strict=True), cfg.shell, tree / a.cfg.dir, env, port)
		procs.wait_healthy(row, cfg.health_path, hide)
		urls[proc] = f"http://127.0.0.1:{port}"
	return ToolResult(ok=True, summary=f"scratch {tag} up: {urls}", data={"tag": tag, "db": db, "urls": urls})


@mcp.tool()
@refusing
def scratch_down(run: str, tag: str) -> ToolResult:
	"""Stop a scratch server and drop its DB."""
	current = registry.require(run, *SCRATCH_STATES)
	if not SCRATCH_TAG.match(tag):
		raise Refused(RefusalCode.bad_input, f"tag must match {SCRATCH_TAG.pattern}")
	ws = load_workspace(current.workspace)
	stopped = build.down(current, ws, f"scratch.{tag}.")
	dropped = []
	for a in build.apps(ws, current):
		if a.cfg.db:
			pg = dbops.Pg(current, services.ensure(current, ws, a.slug, a.name)[a.cfg.db.service])
			if dbops.drop(pg, current.db(f"scratch_{tag}")):
				dropped.append(f"{a.short}.{a.name}")
	return ToolResult(ok=True, summary=f"scratch {tag}: stopped {len(stopped)}, dropped DB in {dropped or 'none'}", data={"stopped": stopped})
