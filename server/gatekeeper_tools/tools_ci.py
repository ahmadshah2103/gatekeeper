"""Tools that decide what a review must check and run: triggers, CI trust, and the repo's own tests as CI runs them."""

from pathlib import Path

from gatekeeper_tools import artifacts, build, ci, github, registry, scratchtest, secrets, services, testruns, workflows, worktrees
from gatekeeper_tools import db as dbops
from gatekeeper_tools import triggers as rules
from gatekeeper_tools.app import mcp, refusing
from gatekeeper_tools.config import App, Workspace, load_workspace
from gatekeeper_tools.model import ACTIVE, PrRef, PrState, RefusalCode, Refused, Run, RunState, ToolResult

TEST_STATES = (RunState.built, RunState.healthy, RunState.helpers)
TIMEOUT = 1800


def _pr(run: Run, repo: str) -> PrState:
	pr = next((p for p in run.prs if p.repo == repo), None)
	if pr is None:
		raise Refused(RefusalCode.not_found, f"{repo} is not a repo of run {run.id}: {[p.repo for p in run.prs]}")
	return pr


def _head(gh: github.GitHub, run: Run, pr: PrState) -> str:
	"""The run's current head of the PR, refusing when GitHub's head has moved past it."""
	recorded = registry.seen_shas(run.id)[pr.repo][-1]
	now = gh.pr(PrRef(repo=pr.repo, number=pr.number)).head_sha
	if now != recorded:
		raise Refused(RefusalCode.head_moved, f"{pr.repo}#{pr.number} head is {now[:12]}; the run has {recorded[:12]}. Call head_check first.")
	return recorded


@mcp.tool()
@refusing
def triggers(run: str) -> ToolResult:
	"""Which conditional tools fire on the run's diff: FIRE or skip per tool, with each repo's reason.

	Rules come from each repo's `tools` switches and `triggers` config, else built-in rules. You may switch on a tool
	that was skipped; switch one off only with a reason in the briefing.
	"""
	current = registry.require(run, *ACTIVE)
	ws = load_workspace(current.workspace)
	gh = github.default()
	files, heads = {}, {}
	for pr in current.prs:
		heads[pr.repo] = _head(gh, current, pr)
		files[pr.repo] = gh.pr_files(PrRef(repo=pr.repo, number=pr.number))
	out = rules.compute({p.repo: ws.repo(p.repo).config for p in current.prs}, files)
	fire = [tool for tool, d in out.items() if d["fire"]]
	skip = [tool for tool, d in out.items() if not d["fire"]]
	return ToolResult(ok=True, summary=f"FIRE {', '.join(fire) or 'none'}; skip {', '.join(skip) or 'none'}", data={"heads": heads, "tools": out})


@mcp.tool()
@refusing
def ci_trust(run: str, repo: str) -> ToolResult:
	"""TRUST or NO-TRUST in CI on the exact head SHA of one PR, and what must still run locally either way.

	On TRUST do not run the full head suites again: run only `must_run`. On NO-TRUST run the full suites once with run_tests.
	"""
	current = registry.require(run, *ACTIVE)
	pr = _pr(current, repo)
	ws = load_workspace(current.workspace)
	profile = ws.repo(repo)
	gh = github.default()
	sha = _head(gh, current, pr)
	result = ci.assess(gh, repo, profile.config.ci, sha, gh.pr_files(PrRef(repo=repo, number=pr.number)))
	path = current.folder / "ci" / f"trust-{profile.config.name}-{sha[:12]}.json"
	art = artifacts.write(path, result.model_dump_json(indent=1), secrets.known(current, ws))
	word = "TRUST" if result.trust else "NO-TRUST"
	why = f": {'; '.join(result.reasons[:3])}" if result.reasons else ""
	return ToolResult(ok=True, summary=f"{repo} {sha[:12]} {word} ({len(result.checks)} checks){why}", data=result.model_dump(), artifacts=[art])


def _app(ws: Workspace, repo: str, suite: workflows.Suite, app: str | None) -> tuple[str, App]:
	apps = ws.repo(repo).config.apps
	if app:
		if app not in apps:
			raise Refused(RefusalCode.not_found, f"{repo} has no app {app}: {sorted(apps)}")
		return app, apps[app]
	if len(apps) == 1:
		return next(iter(apps.items()))
	cwd = next(s.cwd for s in suite.steps if s.kind == "test").strip("./")
	owners = [(name, a) for name, a in apps.items() if a.dir.strip("./") and (cwd + "/").startswith(a.dir.strip("./") + "/")]
	if len(owners) != 1:
		raise Refused(RefusalCode.bad_input, f"{suite.id} needs services; pass app, one of {sorted(apps)}")
	return owners[0]


def _services(current: Run, ws: Workspace, repo: str, suite: workflows.Suite, app: str | None) -> tuple[dict[str, str] | None, int | None]:
	"""The run's own Postgres, on a fresh test DB, and Redis, for a suite whose CI env points at service containers."""
	needs = testruns.service_needs(suite)
	if not needs:
		return None, None
	name, cfg = _app(ws, repo, suite, app)
	pg_env, redis_port = None, None
	if "postgres" in needs and not cfg.db:
		raise Refused(RefusalCode.not_configured, f"CI points {suite.id} at Postgres, and {repo} app {name} has no db in config")
	redis = next((s.name for s in cfg.services if s.image.startswith("redis")), None)
	if "redis" in needs and not redis:
		raise Refused(RefusalCode.not_configured, f"CI points {suite.id} at Redis, and {repo} app {name} has no redis service in config")
	handles = services.ensure(current, ws, repo, name)
	if cfg.db and "postgres" in needs:
		pg = dbops.Pg(current, handles[cfg.db.service])
		db = current.db("test")
		dbops.drop(pg, db)
		dbops.build(pg, db, cfg.db.extensions)
		_, pg_env = dbops.connection(pg, db)
	if redis and "redis" in needs:
		redis_port = handles[redis].port
	return pg_env, redis_port


def _listing(suite: workflows.Suite) -> dict:
	return {
		"id": suite.id,
		"services": suite.services,
		"steps": [{"name": s.name, "kind": s.kind, "cwd": s.cwd, "run": s.run[:300], "env_keys": sorted(s.env)} for s in suite.steps],
		"secrets_left_out": suite.secrets,
		"not_run": suite.not_run,
		"unresolved": suite.unresolved,
	}


@mcp.tool()
@refusing
def run_tests(
	run: str, repo: str, suite: str | None = None, selection: list[str] | None = None, app: str | None = None,
	rerun_reason: str | None = None, timeout: int = TIMEOUT,
) -> ToolResult:
	"""Run one CI test suite on the head worktree the way CI does, or list the suites when `suite` is omitted.

	Suites come from the head's .github/workflows. Env is CI's literal env, with TZ=UTC and CI=true, and nothing from the
	person's env files. Postgres and Redis URLs point at the run's own containers. `selection` (files or args) is
	appended to the single test command. The same suite, SHA and selection run once per run: a repeat returns the
	earlier entry unless `rerun_reason` says why it must run again (a flake check, say).
	"""
	current = registry.require(run, *TEST_STATES)
	_pr(current, repo)
	ws = load_workspace(current.workspace)
	tree = worktrees.path(current, ws.repo(repo).config.name, "head")
	if not tree.is_dir():
		raise Refused(RefusalCode.bad_state, f"{repo} has no head worktree. Call build_up first.")
	sha = build.sha_of(current, repo, "head")
	if worktrees.git("rev-parse", "HEAD", cwd=tree) != sha:
		raise Refused(RefusalCode.head_moved, f"the {repo} worktree is not at the run's head {sha[:12]}. Call build_move first.")
	found = workflows.suites(tree)
	if not found:
		raise Refused(RefusalCode.not_configured, f"no job in {repo}'s .github/workflows at {sha[:12]} runs tests")
	if suite is None:
		return ToolResult(ok=True, summary=f"{len(found)} suite(s): {', '.join(s.id for s in found)}", data={"suites": [_listing(s) for s in found]})
	chosen = next((s for s in found if s.id == suite), None)
	if chosen is None:
		raise Refused(RefusalCode.bad_input, f"no suite {suite!r} at {sha[:12]}. Suites: {[s.id for s in found]}")
	selection = selection or []
	testruns.check_ready(tree, chosen, selection)
	entry, reused = testruns.claim(current, repo, sha, chosen.id, selection, rerun_reason)
	if not reused:
		try:
			svc = _services(current, ws, repo, chosen, app)
			with scratchtest.held(current, tree, f"run_tests {chosen.id}"), build.heavy(f"{run} tests {chosen.id}"):
				entry = testruns.finish(current, testruns.execute(entry, tree, chosen, svc, secrets.known(current, ws), timeout))
		except BaseException:
			testruns.finish(current, entry.model_copy(update={"state": "abandoned"}))
			raise
	log = Path(entry.log)
	art = artifacts.write(log, log.read_text(errors="replace"), secrets.known(current, ws))
	art = art.model_copy(update={"preview": log.read_text()[-artifacts.PREVIEW_CHARS:]})
	head = f"entry {entry.n} already ran {chosen.id} on {sha[:12]}; not run again" if reused else f"entry {entry.n}: {chosen.id} on {sha[:12]}"
	result = f"exit {entry.exit_code}" + (f" at {entry.failed_step}" if entry.failed_step else "")
	return ToolResult(ok=True, summary=f"{head}: {result}, counts {entry.counts}", data={"reused": reused, **entry.model_dump()}, artifacts=[art])
