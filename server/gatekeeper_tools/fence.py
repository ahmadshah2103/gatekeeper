"""Reaching a run's own servers, and nothing else.

Every URL here is built from the run's live process rows: 127.0.0.1 and a recorded port inside the run's block. A caller
names a target, never a host. Requests go over a bare connection, so no proxy setting applies and no redirect is followed.
"""

import http.client
import json
import os
import re
import signal
import subprocess
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from gatekeeper_tools import artifacts, build, procenv, procs, secrets
from gatekeeper_tools.config import Role, Workspace
from gatekeeper_tools.model import Artifact, RefusalCode, Refused, Run

ANON = "anon"
METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
TIMEOUT = 30
AREA = re.compile(r"^[a-z][a-z0-9_-]{0,23}$")
SCRIPT_URL = re.compile(r"(?i)\bhttps?://([^/\s'\"?#\\]*)")
LOCAL_HOSTS = {"127.0.0.1", "localhost"}
# Port 9 is the discard port: a proxy-aware client sends there and fails at once, on this machine.
NO_EGRESS = {
	**{key: "http://127.0.0.1:9" for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")},
	"NO_PROXY": "127.0.0.1,localhost",
	"no_proxy": "127.0.0.1,localhost",
}
RUNNERS = {".py": ["python3", "-I"], ".sh": ["sh"]}


@dataclass(frozen=True)
class Target:
	"""One live server of the run: `<short>.<app>` on the head side, or `scratch:<tag>`."""

	name: str
	app: build.AppRef
	port: int

	@property
	def url(self) -> str:
		return f"http://127.0.0.1:{self.port}"


@dataclass(frozen=True)
class Response:
	status: int
	reason: str
	headers: list[tuple[str, str]]
	body: bytes


def targets(run: Run, ws: Workspace) -> dict[str, Target]:
	"""The run's live servers by name. A repo with one app also answers to its short name alone."""
	live = procs.live(run.id)
	refs = build.apps(ws, run)
	found: dict[str, Target] = {}
	for a in refs:
		row = live.get(a.kind("head", a.main)) if a.main else None
		if row and row.port in run.ports:
			found |= dict.fromkeys(a.names, Target(f"{a.short}.{a.name}", a, row.port))
	for kind, row in live.items():
		parts = kind.split(".")
		if parts[0] != "scratch" or len(parts) != 5 or row.port not in run.ports:
			continue
		_, tag, short, app, proc = parts
		a = next((r for r in refs if (r.short, r.name, r.main) == (short, app, proc)), None)
		if a:
			found[f"scratch:{tag}"] = Target(f"scratch:{tag}", a, row.port)
	return found


def resolve(run: Run, ws: Workspace, target: str | None) -> Target:
	found = targets(run, ws)
	if target is None:
		backend = next((a for a in build.apps(ws, run) if a.cfg.role == Role.backend), None)
		target = f"{backend.short}.{backend.name}" if backend else None
	if target not in found:
		build.require_server(build.apps(ws, run), target)
		raise Refused(RefusalCode.not_found, f"{target or 'no backend'} is not a live server of run {run.id}. Live: {sorted(found) or 'none; call build_up'}")
	return found[target]


def check_path(path: str) -> None:
	"""A path on the target server only: one leading slash, and nothing a URL parser could read as another host."""
	if not path.startswith("/") or path.startswith("//") or "://" in path or "@" in path or "\\" in path or any(c.isspace() or ord(c) < 32 for c in path):
		raise Refused(RefusalCode.bad_input, f"path {path!r} must start with one / and hold no scheme, @, backslash or whitespace")


def send(target: Target, method: str, path: str, body: bytes | None, headers: dict[str, str]) -> Response:
	conn = http.client.HTTPConnection("127.0.0.1", target.port, timeout=TIMEOUT)
	try:
		conn.request(method, path, body=body, headers=headers)
		resp = conn.getresponse()
		return Response(resp.status, resp.reason, resp.getheaders(), resp.read())
	except (OSError, ValueError, http.client.HTTPException) as exc:
		raise Refused(RefusalCode.service_failed, f"{method} {path} on {target.name} failed: {type(exc).__name__}: {exc}") from exc
	finally:
		conn.close()


def _session_path(run: Run, target: Target, actor: str) -> Path:
	return secrets.folder(run) / f"{secrets.SESSION_PREFIX}{target.name.replace(':', '_')}-{actor}"


def check_actor(target: Target, actor: str) -> None:
	if actor == ANON:
		return
	roles = target.app.cfg.actors.roles if target.app.cfg.actors else {}
	if actor not in roles:
		raise Refused(RefusalCode.bad_input, f"actor {actor!r} is not a role of {target.name}. Known: {sorted(roles) + [ANON]}")
	auth = target.app.cfg.auth
	if not auth or auth.kind == "none":
		raise Refused(RefusalCode.not_configured, f"{target.name} has no auth to log {actor} in with; use {ANON}")


def login(run: Run, ws: Workspace, target: Target, actor: str) -> secrets.Session:
	"""Log the actor in per the app's auth config and save the session, mode 600, in the run's secrets folder."""
	cfg = target.app.cfg
	auth, form = cfg.auth, cfg.auth.login
	check_path(form.path)
	fields = {form.user_field: cfg.actors.roles[actor].login, form.password_field: secrets.actor_password(run, ws, cfg)}
	if form.body == "json":
		body, ctype = json.dumps(fields).encode(), "application/json"
	else:
		body, ctype = urllib.parse.urlencode(fields).encode(), "application/x-www-form-urlencoded"
	resp = send(target, form.method, form.path, body, {"Content-Type": ctype})
	if resp.status >= 400:
		raise Refused(RefusalCode.command_failed, f"login as {actor} on {target.name} got {resp.status}")
	cookies = dict(c.split(";", 1)[0].strip().split("=", 1) for k, c in resp.headers if k.lower() == "set-cookie" and "=" in c.split(";", 1)[0])
	if auth.kind == "session_cookie":
		if not cookies:
			raise Refused(RefusalCode.command_failed, f"login as {actor} on {target.name} set no cookie")
		value = "; ".join(f"{k}={v}" for k, v in cookies.items())
		session = secrets.Session(header="Cookie", value=value, parts=list(cookies.values()))
	else:
		token = _token(auth.token_from, cookies, resp.body)
		if not token:
			raise Refused(RefusalCode.command_failed, f"login as {actor} on {target.name} returned no token at {auth.token_from}")
		session = secrets.Session(header="Authorization", value=f"Bearer {token}", parts=[token])
	secrets.write_private(_session_path(run, target, actor), session.model_dump_json())
	return session


def _token(source: str, cookies: dict[str, str], body: bytes) -> str | None:
	kind, _, key = source.partition(":")
	if kind == "cookie":
		return cookies.get(key)
	try:
		node = json.loads(body)
	except ValueError:
		return None
	for part in key.split("."):
		node = node.get(part) if isinstance(node, dict) else None
	return node if isinstance(node, str) else None


def session(run: Run, ws: Workspace, target: Target, actor: str) -> secrets.Session:
	path = _session_path(run, target, actor)
	return secrets.Session.model_validate_json(path.read_text()) if path.is_file() else login(run, ws, target, actor)


def numbered(folder: Path, name: Callable[[int], str]) -> Path:
	"""The next free numbered file in folder, claimed atomically so parallel callers never share one."""
	folder.mkdir(parents=True, exist_ok=True)
	n = sum(1 for _ in folder.iterdir()) + 1
	while True:
		path = folder / name(n)
		try:
			os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
			return path
		except FileExistsError:
			n += 1


def inside(root: Path, raw: str, what: str) -> Path:
	path = Path(raw) if Path(raw).is_absolute() else root / raw
	real = path.resolve()
	if not real.is_relative_to(root.resolve()) or not real.is_file():
		raise Refused(RefusalCode.bad_input, f"{what} {raw} is not a file inside {root}")
	return real


def request(run: Run, ws: Workspace, actor: str, method: str, path: str, target: str | None, body_file: str | None,
	headers: dict[str, str]) -> tuple[dict, Artifact]:
	method = method.upper()
	if method not in METHODS:
		raise Refused(RefusalCode.bad_input, f"method must be one of {sorted(METHODS)}")
	check_path(path)
	t = resolve(run, ws, target)
	check_actor(t, actor)
	body = inside(run.folder, body_file, "body_file").read_bytes() if body_file else None
	headers = dict(headers)
	if body is not None and body_file.endswith(".json") and not any(k.lower() == "content-type" for k in headers):
		headers["Content-Type"] = "application/json"
	auth = session(run, ws, t, actor) if actor != ANON else None

	def attempt(auth: secrets.Session | None) -> Response:
		sent = {k: v for k, v in headers.items() if not auth or k.lower() != auth.header.lower()}
		return send(t, method, path, body, sent | ({auth.header: auth.value} if auth else {}))

	resp = attempt(auth)
	relogged = bool(auth) and resp.status == 401
	if relogged:
		resp = attempt(login(run, ws, t, actor))
	hide = secrets.known(run, ws)
	shown = [(k, secrets.redact(f"{k}: {v}", hide).split(": ", 1)[1]) for k, v in resp.headers]
	text = "\n".join([f"{method} {path} as {actor} on {t.name}", f"HTTP {resp.status} {resp.reason}", *(f"{k}: {v}" for k, v in shown), "",
		resp.body.decode(errors="replace")])
	art = artifacts.write(numbered(run.folder / "http", lambda n: f"{n}-{method}.txt"), text, hide)
	data = {"status": resp.status, "reason": resp.reason, "headers": shown, "target": t.name, "actor": actor, "relogged": relogged, "body_bytes": len(resp.body)}
	return data, art


def check_urls(run: Run, text: str, script: str) -> None:
	for authority in SCRIPT_URL.findall(text):
		host, _, port = authority.rpartition(":") if ":" in authority else (authority, "", "")
		if "@" in authority or host.lower() not in LOCAL_HOSTS or not port.isdigit() or int(port) not in run.ports:
			raise Refused(RefusalCode.bad_input, f"{script} names http(s)://{authority}, which is not a run port "
				f"({run.ports.start}-{run.ports.stop - 1} on 127.0.0.1). Read URLs from GK_URLS.")


def script(run: Run, ws: Workspace, area: str, raw: str, actor: str | None, timeout: float) -> tuple[dict, Artifact]:
	"""Run one proof script of an area. See the run_script tool for the fence it runs inside."""
	build.require_server(build.apps(ws, run))
	if not AREA.match(area):
		raise Refused(RefusalCode.bad_input, f"area must match {AREA.pattern}")
	proofs = run.folder / "proofs" / area
	path = inside(proofs, raw, "script")
	if path.suffix not in RUNNERS:
		raise Refused(RefusalCode.bad_input, f"script must end in one of {sorted(RUNNERS)}")
	check_urls(run, path.read_text(errors="replace"), raw)
	found = targets(run, ws)
	env = {k: os.environ[k] for k in procenv.BASE_KEYS if k in os.environ} | NO_EGRESS
	env["GK_URLS"] = json.dumps({name: t.url for name, t in found.items()})
	if actor:
		t = resolve(run, ws, None)
		check_actor(t, actor)
		if actor != ANON:
			auth = session(run, ws, t, actor)
			env["GK_AUTH"] = f"{auth.header}: {auth.value}"
	proc = subprocess.Popen([*RUNNERS[path.suffix], str(path)], cwd=proofs, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
		stderr=subprocess.STDOUT, start_new_session=True)
	try:
		out, _ = proc.communicate(timeout=timeout)
		code = proc.returncode
	except subprocess.TimeoutExpired:
		os.killpg(proc.pid, signal.SIGKILL)
		out, _ = proc.communicate()
		code = None
	rel = path.relative_to(proofs.resolve())
	status = f"timed out after {timeout:.0f} s" if code is None else f"exit {code}"
	head = f"$ {' '.join(RUNNERS[path.suffix])} {rel}\n# {status}\n"
	art = artifacts.write(numbered(proofs / "out", lambda n: f"{path.stem}-{n}.txt"), head + out.decode(errors="replace"), secrets.known(run, ws))
	return {"exit": code, "timed_out": code is None, "script": str(rel)}, art
