"""The UX grid: screenshots of every frontend page at every configured width and theme, with what each shot flags.

Pages come from `ux.routes_file` (the manual routes format), else from an adapter with `ux_routes`, read from the side's
checkout. A `{name}` segment is filled from `params`; a page with a segment left unfilled is skipped and listed. The
browser runs in node with the plugin's own Playwright, signed in as an actor through a cookie file the server writes and
deletes, so no session value reaches a command line.
"""

import json
import os
import re
from pathlib import Path

from gatekeeper_tools import artifacts, build, fence, procenv, procs, secrets, toolbin, toolcache, worktrees
from gatekeeper_tools.adapters import base as adapters
from gatekeeper_tools.adapters.manual import ManualAdapter
from gatekeeper_tools.config import Role, Workspace
from gatekeeper_tools.model import Artifact, RefusalCode, Refused, Run

WIDTHS = [320, 375, 720, 1440]
AXE_WIDTH = 1440
SCRIPT = toolbin.NODE_DIR / "ux_grid.mjs"
SECONDS_PER_SHOT = 30
SHOWN = 20


def app_ref(run: Run, ws: Workspace, role: Role, app: str | None) -> build.AppRef:
	"""The run's one app of this role, or the one named `<repo short>.<app>`."""
	refs = [a for a in build.apps(ws, run) if a.cfg.role == role and app in (None, f"{a.short}.{a.name}")]
	if len(refs) != 1:
		build.require_server(build.apps(ws, run), app)
		names = [f"{a.short}.{a.name}" for a in build.apps(ws, run) if a.cfg.role == role]
		raise Refused(RefusalCode.not_configured, f"run {run.id} needs exactly one {role} app here; {role}s: {names or 'none'}. Pass app.")
	return refs[0]


def live_target(run: Run, a: build.AppRef, side: str) -> fence.Target:
	"""The app's server at this side, refusing unless it is up and answers its health path."""
	row = procs.live(run.id).get(a.kind(side, a.main))
	health = a.cfg.build.processes[a.main].health_path
	if not row or row.port not in run.ports or (health and not procs.answers(row, health)):
		raise Refused(RefusalCode.bad_state, f"{a.short}.{a.name} at {side} is not up and healthy. Call build_up with side={side}, then health.")
	return fence.Target(f"{a.short}.{a.name}" if side == "head" else f"{side}:{a.short}.{a.name}", a, row.port)


def cookies(run: Run, ws: Workspace, backend: fence.Target, actor: str) -> list[dict]:
	"""The actor's session cookies, from a login on the backend. Cookies on 127.0.0.1 reach every port of it."""
	fence.check_actor(backend, actor)
	session = fence.session(run, ws, backend, actor)
	if session.header != "Cookie":
		raise Refused(RefusalCode.unsupported, f"{backend.name} signs in with {session.header}; a browser can only be handed a cookie session. Use actor anon.")
	return [{"name": k.strip(), "value": v} for k, v in (p.split("=", 1) for p in session.value.split(";") if "=" in p)]


def default_actor(a: build.AppRef) -> str:
	actors = a.cfg.actors
	if not a.cfg.auth or a.cfg.auth.kind == "none" or not actors:
		return fence.ANON
	return next((r for r in actors.roles if r not in (actors.free_actor, actors.other_tenant)), next(iter(actors.roles)))


def pages(run: Run, ws: Workspace, a: build.AppRef, side: str) -> list[adapters.UxRoute]:
	tree = worktrees.path(run, a.short, side)
	if a.cfg.ux.routes_file:
		ctx = procenv.static_ctx(a.profile, tree, a.name)
		file = Path(procenv.substitute(a.cfg.ux.routes_file, ctx))
		file = file if file.is_absolute() else tree / file
		return ManualAdapter().ux_routes(adapters.AppCheckout(dir=file.parent, entry=file.name, env={}))
	adapter = next((adapters.get(i) for i in a.cfg.adapters if adapters.Cap.ux_routes in adapters.get(i).capabilities), None)
	if adapter is None:
		raise Refused(RefusalCode.unsupported, f"{a.short}.{a.name} has no ux.routes_file and no adapter with ux_routes (nextjs, manual). Pass routes.")
	return adapter.ux_routes(adapters.AppCheckout(dir=tree / a.cfg.dir, entry=a.cfg.entry, env={}))


def fill(paths: list[str], params: dict[str, str]) -> tuple[list[str], list[str]]:
	"""Concrete paths with `{name}` filled from params, and the paths left out because a name has no value."""
	done, skipped = [], []
	for p in paths:
		concrete = re.sub(r"\{([^{}]+)\}", lambda m: params.get(m.group(1), m.group(0)), p)
		if "{" in concrete:
			skipped.append(p)
		else:
			done.append(concrete)
	return list(dict.fromkeys(done)), skipped


def route_ids(paths: list[str]) -> list[str]:
	"""A folder name per path, numbered when two paths would share one, so no shot overwrites another."""
	ids: list[str] = []
	for p in paths:
		base = re.sub(r"[^a-z0-9]+", "-", p.lower()).strip("-") or "root"
		ids.append(base if base not in ids else f"{base}-{len(ids) + 1}")
	return ids


def _violation(v: dict) -> str:
	return f"{v['id']} ({v['impact']}, {v['nodes']} nodes)"


def index(manifest: dict, side: str, actor: str) -> tuple[str, dict]:
	"""The grid's flags as markdown and as data: shots with overflow, console errors or failed requests, and axe violations."""
	shots = manifest["shots"]
	flags = {
		"overflow": [f"{s['file']}: {s['overflow']['scrollWidth']} > {s['overflow']['clientWidth']}" for s in shots if s.get("overflow")],
		"console": [f"{s['file']}: {' | '.join(s['consoleErrors'][:2])}" for s in shots if s.get("consoleErrors")],
		"failed_requests": [f"{s['file']}: {' | '.join(s['failedRequests'][:3])}" for s in shots if s.get("failedRequests")],
		"errors": [f"{s['file']}: {s['error']}" for s in shots if s.get("error")],
		"axe": [f"{a['path']} {a['theme']} w{a['width']}: {a.get('error') or ', '.join(map(_violation, a['violations']))}"
			for a in manifest["axe"] if a.get("error") or a["violations"]],
	}
	lines = [f"# UX grid, {side}, as {actor}", "", f"{len(shots)} shots, {len(manifest['axe'])} axe runs, {manifest.get('seconds')} s. Paths are relative to this folder.", ""]
	for name, rows in flags.items():
		lines += [f"## {name.replace('_', ' ').capitalize()} ({len(rows)})", *(f"- {r}" for r in rows), ""]
	return "\n".join(lines), flags


def shoot(run: Run, ws: Workspace, side: str, app: str | None, actor: str | None, routes: list[str] | None, params: dict[str, str]) -> tuple[dict, list[Artifact]]:
	fe = app_ref(run, ws, Role.frontend, app)
	target = live_target(run, fe, side)
	listed = [r.path for r in pages(run, ws, fe, side)] if routes is None else routes
	for p in listed:
		fence.check_path(p)
	paths, skipped = fill(listed, params)
	if not paths:
		raise Refused(RefusalCode.bad_input, f"no page to shoot: {len(skipped)} need params ({skipped[:SHOWN]})")
	backend = next((a for a in build.apps(ws, run) if a.cfg.role == Role.backend), None)
	actor = actor or (default_actor(backend) if backend else fence.ANON)
	node, modules = toolcache.require("node"), toolcache.require("playwright")
	toolcache.require("chromium")
	out = toolbin.out_dir(run.folder / "ux" / side)
	cookie_file = None
	if actor != fence.ANON:
		if backend is None:
			raise Refused(RefusalCode.not_configured, f"run {run.id} has no backend to log {actor} in on. Use actor anon.")
		cookie_file = secrets.folder(run) / f"uxgrid-{side}-{out.name}.json"
		secrets.write_private(cookie_file, json.dumps(cookies(run, ws, live_target(run, backend, side), actor)))
	widths = fe.cfg.ux.viewports or WIDTHS
	cfg = {
		"modules": str(modules), "fe": target.url, "out": str(out), "cookieFile": str(cookie_file) if cookie_file else None,
		"routes": [{"id": i, "path": p} for i, p in zip(route_ids(paths), paths, strict=True)], "widths": widths,
		"themes": ["light", "dark"] if fe.cfg.ux.dark_mode else ["light"], "axeWidth": AXE_WIDTH if AXE_WIDTH in widths else max(widths),
	}
	(out / "config.json").write_text(json.dumps(cfg, indent=1))
	env = {k: os.environ[k] for k in (*procenv.BASE_KEYS, "PLAYWRIGHT_BROWSERS_PATH") if k in os.environ}
	shots = len(paths) * len(widths) * len(cfg["themes"])
	try:
		with build.heavy(f"{run.id} ux_grid {side}"):
			code, log = toolbin.run([str(node), str(SCRIPT), str(out / "config.json")], out, env, 60 + SECONDS_PER_SHOT * shots)
	finally:
		if cookie_file:
			cookie_file.unlink(missing_ok=True)
	hide = secrets.known(run, ws)
	arts = [artifacts.write(out / "node.log", f"# exit {code}\n{log}", hide)]
	if code != 0 or not (out / "manifest.json").is_file():
		raise Refused(RefusalCode.command_failed, f"the UX grid {'timed out' if code is None else f'exited {code}'}. Log {out / 'node.log'}: {secrets.redact(log, hide)[-600:]}")
	manifest = json.loads((out / "manifest.json").read_text())
	arts.append(artifacts.write(out / "manifest.json", json.dumps(manifest, indent=1), hide))
	text, flags = index(manifest, side, actor)
	arts.append(artifacts.write(out / "index.md", text, hide))
	data = {"side": side, "fe": target.name, "actor": actor, "folder": str(out), "shots": len(manifest["shots"]), "pages": paths, "skipped": skipped,
		"counts": {k: len(v) for k, v in flags.items()}, "flags": {k: v[:SHOWN] for k, v in flags.items()}}
	return data, arts
