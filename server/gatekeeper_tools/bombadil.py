"""Bombadil, Antithesis's property-based UI fuzzer, against a scratch copy of the run's frontend.

Random clicks write data, so the frontend it explores is a scratch one: the head build's processes started again on new
ports, with `${URL:...}` pointing the backend at a scratch backend the caller started with scratch_up. Values the build
baked in at build time keep the head backend; a frontend that bakes its API origin needs its own build for full isolation.

Bombadil 0.8.1 takes cookies only as command-line arguments, which any `ps` shows. So the server runs a small reverse
proxy in its own process in front of the scratch frontend. The proxy adds the actor's session cookie to every request,
and Bombadil targets the proxy with no cookie argument, fenced to the proxy's origin.
"""

import http.client
import http.server
import json
import os
import threading
from contextlib import contextmanager

from gatekeeper_tools import artifacts, build, fence, procenv, procs, secrets, toolbin, toolcache, uxgrid, worktrees
from gatekeeper_tools.config import Role, Switch, Workspace
from gatekeeper_tools.model import Artifact, ProcRow, RefusalCode, Refused, Run

TAG = "bombadil"
SPEC = toolbin.ASSETS / "bombadil" / "spec.ts"
GRACE = 120
RAN = (0, 2)  # 0 completed, 2 found property violations
HOP = {"connection", "keep-alive", "proxy-connection", "transfer-encoding", "te", "trailer", "upgrade", "host", "content-length"}


def jar(header: str | None) -> dict[str, str]:
	return dict(p.strip().split("=", 1) for p in (header or "").split(";") if "=" in p)


@contextmanager
def cookie_proxy(upstream: int, port: int, cookie: str | None):
	"""Serve 127.0.0.1:port, forwarding every request to 127.0.0.1:upstream with the cookie added. Yields the proxy origin."""
	origin, target = f"http://127.0.0.1:{port}", f"http://127.0.0.1:{upstream}"

	class Forward(http.server.BaseHTTPRequestHandler):
		def forward(self):
			length = int(self.headers.get("Content-Length") or 0)
			body = self.rfile.read(length) if length else None
			headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP | {"cookie"}}
			cookies = jar(self.headers.get("Cookie")) | jar(cookie)
			if cookies:
				headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
			conn = http.client.HTTPConnection("127.0.0.1", upstream, timeout=60)
			try:
				conn.request(self.command, self.path, body=body, headers=headers)
				resp = conn.getresponse()
				data = resp.read()
			except (OSError, http.client.HTTPException) as exc:
				self.send_error(502, f"scratch frontend: {type(exc).__name__}")
				return
			finally:
				conn.close()
			self.send_response(resp.status, resp.reason)
			for k, v in resp.getheaders():
				if k.lower() not in HOP:
					self.send_header(k, v.replace(target, origin) if k.lower() == "location" else v)
			self.send_header("Content-Length", str(len(data)))
			self.end_headers()
			self.wfile.write(data)

		do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = forward

		def log_message(self, *args):
			pass

	server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Forward)
	thread = threading.Thread(target=server.serve_forever, daemon=True)
	thread.start()
	try:
		yield origin
	finally:
		server.shutdown()
		server.server_close()


def scratch_frontend(run: Run, ws: Workspace, fe: build.AppRef, backend: fence.Target) -> list[ProcRow]:
	"""The head build's frontend processes on new ports, its `${URL:...}` for the backend's app pointing at the scratch backend."""
	hide = secrets.known(run, ws)
	live = procs.live(run.id)
	for kind, row in live.items():
		if kind.startswith(f"scratch.{TAG}."):
			procs.stop(row, hide)
	urls = {}
	for a in build.apps(ws, run):
		row = live.get(a.kind("head", a.main))
		url = backend.url if (a.slug, a.name) == (backend.app.slug, backend.app.name) else f"http://127.0.0.1:{row.port}" if row else None
		if url:
			urls[f"URL:{a.short}.{a.name}"] = url
			if len(a.profile.config.apps) == 1:
				urls[f"URL:{a.short}"] = url
	tree = worktrees.path(run, fe.short, "head")
	ctx, extra_env, _ = build.app_env(run, ws, fe, tree, urls, None)
	taken = {row.port for row in procs.live(run.id).values() if row.port}
	rows = []
	try:
		for proc, cfg in fe.cfg.build.processes.items():
			port = procs.free_port(run, taken)
			taken.add(port)
			proc_ctx = ctx | {"PORT": str(port)}
			env = procenv.build(ws, fe.profile, fe.name, proc_ctx, strict=True) | extra_env | {"PORT": str(port)}
			row = procs.start(run, f"scratch.{TAG}.{fe.short}.{fe.name}.{proc}", procenv.substitute(cfg.cmd, proc_ctx, strict=True), cfg.shell,
				tree / fe.cfg.dir, env, port)
			rows.append(row)
			procs.wait_healthy(row, cfg.health_path, hide)
	except Refused:
		for row in rows:
			procs.stop(row, hide)
		raise
	return rows


def candidates(trace_json: str) -> tuple[int, list[dict]]:
	"""States explored, and one BOMB-n candidate per violated property, from `bombadil trace --json` output."""
	states = [r for r in (json.loads(line) for line in trace_json.splitlines() if line.strip().startswith("{")) if "index" in r and "metadata" in r]
	props: dict[str, dict] = {}
	for st in states:
		path = "/" + st["metadata"].get("state", {}).get("url", "").split("://", 1)[-1].partition("/")[2]
		for v in st["metadata"].get("violations") or []:
			entry = props.setdefault(v["name"], {"states": 0, "first_state": st["index"], "paths": []})
			entry["states"] += 1
			if path not in entry["paths"] and len(entry["paths"]) < 5:
				entry["paths"].append(path)
	return len(states), [{"id": f"BOMB-{i}", "property": name, "area": "ux", **e} for i, (name, e) in enumerate(props.items(), 1)]


def explore(run: Run, ws: Workspace, backend: str, actor: str | None, path: str, width: int, height: int, seconds: int,
	app: str | None) -> tuple[dict, list[Artifact]]:
	fe = uxgrid.app_ref(run, ws, Role.frontend, app)
	if fe.profile.config.tools.bombadil is Switch.off:
		raise Refused(RefusalCode.not_configured, f"bombadil is off in {fe.slug}'s config (tools.bombadil). Switch it on there to run it.")
	binary, chrome = toolcache.require("bombadil"), toolcache.require("chromium")
	b = fence.resolve(run, ws, backend)
	if not b.name.startswith("scratch:") or b.app.cfg.role != Role.backend:
		raise Refused(RefusalCode.bad_input, f"{b.name} is not a scratch backend. Random clicks write data: call scratch_up and pass backend=scratch:<tag>.")
	fence.check_path(path)
	actor = actor or uxgrid.default_actor(b.app)
	cookie = None
	if actor != fence.ANON:
		cookie = "; ".join(f"{c['name']}={c['value']}" for c in uxgrid.cookies(run, ws, b, actor))
	out = toolbin.out_dir(run.folder / "bombadil")
	trace = out / "trace.bin"
	env = {k: os.environ[k] for k in procenv.BASE_KEYS if k in os.environ} | {"CHROME": str(chrome)}
	with build.heavy(f"{run.id} bombadil"):
		rows = scratch_frontend(run, ws, fe, b)
		try:
			port = procs.free_port(run, {row.port for row in procs.live(run.id).values() if row.port})
			main = next(row for row in rows if row.kind.endswith(f".{fe.main}"))
			with cookie_proxy(main.port, port, cookie) as origin:
				argv = [str(binary), "browser", "test", "--headless", "--no-sandbox", "--width", str(width), "--height", str(height),
					"--time-limit", f"{seconds}s", "--allow-url", f"{origin}/*", "--output-path", str(trace), "--output-path-overwrite", origin + path, str(SPEC)]
				code, log = toolbin.run(argv, SPEC.parent, env, seconds + GRACE)
		finally:
			hide = secrets.known(run, ws)
			for row in rows:
				procs.stop(row, hide)
	arts = [artifacts.write(out / "run.log", f"$ bombadil browser test <proxy>{path} spec.ts --width {width} --height {height}\n# exit {code}\n{log}", hide)]
	if code not in RAN:
		raise Refused(RefusalCode.command_failed, f"bombadil {'timed out' if code is None else f'exited {code}'}. Log {out / 'run.log'}: {secrets.redact(log, hide)[-600:]}")
	tcode, tlog = toolbin.run([str(binary), "trace", str(trace), "--json"], out, env, 300)
	if tcode != 0:
		raise Refused(RefusalCode.command_failed, f"bombadil trace exited {tcode}: {secrets.redact(tlog, hide)[-600:]}")
	states, found = candidates(tlog)
	arts.append(artifacts.write(out / "candidates.json", json.dumps(found, indent=1), hide))
	return {"folder": str(out), "frontend": f"{fe.short}.{fe.name}", "backend": b.name, "actor": actor, "path": path, "width": width,
		"seconds": seconds, "exit": code, "states": states, "candidates": found, "trace": str(trace)}, arts
