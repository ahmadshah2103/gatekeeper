"""Check runners: TLC, Hypothesis, Semgrep and the gate check. Each returns its candidates in the ledger's shape, for the
owning helper to triage and record with record_finding, and keeps its full output in files under the run folder."""

from pathlib import Path

from gatekeeper_tools import build, fence, gates, proptest, registry, runners, scratchtest, semgrep_delta, tlc, toolcache
from gatekeeper_tools.app import mcp, refusing
from gatekeeper_tools.config import Role, load_workspace
from gatekeeper_tools.model import RefusalCode, Refused, Run, ToolResult


def _proof_file(run: Run, raw: str, what: str, *suffixes: str) -> Path:
	"""A file in the run's proofs folder, given relative to the run folder or absolute."""
	path = fence.inside(run.folder, raw, what)
	if not path.is_relative_to((run.folder / "proofs").resolve()) or path.suffix not in suffixes:
		raise Refused(RefusalCode.bad_input, f"{what} {raw} must be a {' or '.join(suffixes)} file in {run.folder / 'proofs'}")
	return path


@mcp.tool()
@refusing
def run_tlc(run: str, spec: str, cfg: str, negative_cfg: str | None = None, repo: str | None = None, timeout: int = 300,
	disk_cap_mb: int = 512, heap_mb: int = 1024, workers: int = 1) -> ToolResult:
	"""Check a TLA+ spec with TLC. spec and both configs are files in the run's proofs folder; sibling .tla modules are copied too.

	negative_cfg is the same model with the PR's guard switched off. It must fail, or the invariants test nothing: without
	it a pass is labelled "unchecked model", and when it passes too the result is "vacuous". TLC's state folder sits in the
	run and is deleted after each check; past disk_cap_mb, TLC is killed, its output kept, and the tool refuses. A
	violation comes back as a TLA candidate on repo's head (default: the run's first PR).
	"""
	current = registry.require(run, *runners.STATES)
	if min(timeout, disk_cap_mb, heap_mb, workers) < 1:
		raise Refused(RefusalCode.bad_input, "timeout, disk_cap_mb, heap_mb and workers must be at least 1")
	spec_path = _proof_file(current, spec, "spec", ".tla")
	cfgs = [_proof_file(current, raw, name, ".cfg") for raw, name in ((cfg, "cfg"), (negative_cfg, "negative_cfg")) if raw]
	heads = registry.seen_shas(run)
	slug = repo or current.prs[0].repo
	if slug not in heads:
		raise Refused(RefusalCode.bad_input, f"{slug} is not a repo of run {run}")
	java, jar = toolcache.require("java"), toolcache.require("tla2tools")
	checks = [tlc.check(current, java, jar, spec_path, c, timeout, disk_cap_mb, heap_mb, workers) for c in cfgs]
	main, negative = checks[0], (checks[1] if len(checks) > 1 else None)
	label = tlc.label(main, negative)
	found = [tlc.candidate(current, slug, heads[slug][-1], spec_path, main)] if main.status is tlc.Status.violation else []
	data, art = runners.save_candidates(main.out, found)
	data |= {"status": main.status, "label": label, "negative": negative.status if negative else None, "seconds": round(sum(c.seconds for c in checks), 1)}
	return ToolResult(ok=True, summary=f"TLC {spec_path.name}: {label}", data=data, artifacts=[*(a for c in checks for a in (c.result, c.log)), art])


@mcp.tool()
@refusing
def run_hypothesis(run: str, test: str, repo: str | None = None, app: str | None = None, db: bool = False,
	env: dict[str, str] | None = None, timeout: int = 900) -> ToolResult:
	"""Run one Hypothesis property test with pytest in the app's own venv at the head checkout.

	test is a .py file in the run's proofs folder; the head app directory and the test's folder are on PYTHONPATH. env adds
	variables, for example to point the test at a known-bad version once and show it can fail. db gives the test its own
	clone of the head's seeded DB through the usual DB variables, dropped afterwards. A falsified property comes back as a
	HYP candidate with Hypothesis's shrunk example.
	"""
	current = registry.require(run, *runners.STATES)
	ws = load_workspace(current.workspace)
	a = runners.app_ref(ws, current, repo, app)
	test_path = _proof_file(current, test, "test", ".py")
	result, arts, out = proptest.execute(current, ws, a, test_path, db, env or {}, timeout)
	found = [proptest.candidate(current, a, test_path, result, arts)] if result["status"] == "falsified" else []
	data, art = runners.save_candidates(out, found)
	return ToolResult(ok=True, summary=f"{test_path.name} on {a.short}.{a.name}: {result['status']}", data=result | data, artifacts=[*arts, art])


@mcp.tool()
@refusing
def run_scratch_test(run: str, test: str, repo: str | None = None, app: str | None = None, place: str | None = None,
	timeout: int = 900) -> ToolResult:
	"""Run one scratch test from the run's proofs folder inside the head checkout, so it uses the repo's own fixtures, then take
	it out again. Nothing it adds stays in the worktree.

	test is a .py file (pytest from the app's .venv) or a JS or TS test (vitest or jest from the app's node_modules). The copy
	goes in place, a folder of the repo; by default the folder the test mirrors under `proofs/<area>/scratch/`, else the app's
	folder. It runs with the app's env and, when the app has a database, a fresh clone of the seeded one, dropped afterwards.
	The log goes to `proofs/<area>/out/`: cite `proof` as a finding's proof and `proven_at` as its head. A failing test is
	`tested` evidence. Refuses busy while run_tests or another scratch test holds the worktree.
	"""
	current = registry.require(run, *runners.STATES)
	ws = load_workspace(current.workspace)
	a = runners.app_ref(ws, current, repo, app)
	test_path = _proof_file(current, test, "test", ".py", *sorted(scratchtest.JS))
	data, art = scratchtest.execute(current, ws, a, test_path, place, timeout)
	counts = f", counts {data['counts']}" if data["counts"] else ""
	return ToolResult(ok=True, summary=f"{test_path.name} on {a.short}.{a.name} at {data['proven_at'][a.slug][:12]}: {data['status']}{counts}",
		data=data, artifacts=[art])


@mcp.tool()
@refusing
def run_semgrep(run: str, repo: str, app: str | None = None) -> ToolResult:
	"""Scan the files the PR changes in one app with Semgrep, and return only the hits that are new against base.

	Rules come in layers: the plugin's generic pack, a pack per adapter of the app, and the workspace's own pack in
	`<profile>/semgrep/`. When no layer has a rule for the changed files' languages, the tool refuses with no_rules rather
	than report 0 findings. New hits come back as SG candidates, one per rule and file.
	"""
	current = registry.require(run, *runners.STATES)
	a = runners.app_ref(load_workspace(current.workspace), current, repo, app)
	data, arts, found = semgrep_delta.delta(current, a, toolcache.require("semgrep"))
	extra, art = runners.save_candidates(Path(arts[0].path).parent, found)
	summary = f"semgrep {a.short}.{a.name}: {len(data['files'])} file(s), {data['head_hits']} hit(s) at head, {data['new_hits']} new, {len(found)} candidate(s)"
	return ToolResult(ok=True, summary=summary, data=data | extra, artifacts=[*arts, art])


@mcp.tool()
@refusing
def gate_check(run: str, repo: str | None = None, app: str | None = None, target: str | None = None) -> ToolResult:
	"""Find routes the PR adds or changes that carry a weaker gate than their siblings, and prove the gates on a live server.

	Routes come from the app's adapter at head and base; repo and app default to the run's one backend. With target (a live
	server of the run, best a scratch server with the gate switched on), the config's control request goes first as the
	free actor and must get its status, or the tool refuses gate_off: a gate that is off proves nothing. Then every route
	of each gate class named in the free actor's `expect` is sent as the free actor and must be refused, and so is each
	weaker route. Results come back per class, with GATE candidates for weaker routes and routes the free actor got through.
	"""
	current = registry.require(run, *runners.STATES)
	ws = load_workspace(current.workspace)
	if target:
		build.require_server(build.apps(ws, current), target)
	a = runners.app_ref(ws, current, repo, app, None if repo or app else Role.backend)
	data, arts, found = gates.check(current, ws, a, target)
	extra, art = runners.save_candidates(Path(arts[0].path).parent, found)
	proved = "; ".join(f"{cls} refused {n.get('refused', 0)}/{n['routes']}" for cls, n in (data["matrix"] or {}).get("classes", {}).items())
	summary = f"gate check {a.short}.{a.name}: {data['changed']} changed route(s), {len(data['weaker'])} weaker; {proved or 'matrix not run'}; {len(found)} candidate(s)"
	return ToolResult(ok=True, summary=summary, data=data | extra, artifacts=[*arts, art])
