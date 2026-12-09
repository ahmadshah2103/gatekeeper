"""run_schemathesis, ux_grid and run_bombadil against tiny fixture servers, through the real stdio server.

Each runner uses the real outside tool when it is installed and skips, naming the install command, when it is not.
"""

import http.server
import json
import socket
import threading
import urllib.request
from pathlib import Path

import pytest
import yaml
from localtools import needs, overrides, pin_then_tamper
from test_build import Remote, edit, git
from test_db import DOCKER, IMAGE
from test_http import DEV_PASSWORD
from test_http import SERVER as LOGIN_SERVER

from gatekeeper_tools import apifuzz, bombadil, procs, registry, secrets, services
from gatekeeper_tools.config import load_workspace


def stop_all(run_id):
	for row in registry.procs(run_id):
		procs.stop(row, [], grace=2)


@pytest.fixture
def machine(env, monkeypatch):
	env.vars["GATEKEEPER_GIT_REMOTE"] = str(env.root / "remotes" / "{slug}")
	env.vars |= overrides()
	for key, value in env.vars.items():
		monkeypatch.setenv(key, value)
	password = env.root / "dev-password"
	password.write_text(DEV_PASSWORD + "\n")
	password.chmod(0o600)
	env.machine["dev_password_file"] = str(password)
	env.password = password
	yield env
	for run in registry.all_runs():
		stop_all(run.id)
	services.down()


def login_app(env, extra=None):
	def change(cfg):
		cfg.pop("db")
		cfg.pop("services")
		cfg["build"] = {"build": "true", "env": {"PW_FILE": str(env.password)}, "processes": {"web": {"cmd": "python3 server.py ${PORT}", "health_path": "/health"}}}
		cfg["auth"] = {"kind": "session_cookie", "login": {"path": "/login"}, "password": "dev_password_file"}
		(extra or (lambda c: None))(cfg)

	edit(env, "api", change)


# --- run_schemathesis

API = """import http.server, json, secrets, sys
SESSIONS = {}
class H(http.server.BaseHTTPRequestHandler):
	def reply(self, status, body, headers=()):
		data = json.dumps(body).encode()
		self.send_response(status)
		self.send_header("Content-Type", "application/json")
		for k, v in headers:
			self.send_header(k, v)
		self.send_header("Content-Length", str(len(data)))
		self.end_headers()
		self.wfile.write(data)
	def do_POST(self):
		if self.path != "/login":
			return self.reply(405, {}, [("Allow", "GET")])
		fields = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
		if fields["password"] != open(sys.argv[2]).read().strip():
			return self.reply(401, {})
		sid = secrets.token_hex(16)
		SESSIONS[sid] = fields["email"]
		self.reply(200, {}, [("Set-Cookie", f"sid={sid}; Path=/")])
	def do_GET(self):
		jar = dict(p.strip().split("=", 1) for p in self.headers.get("Cookie", "").split(";") if "=" in p)
		if self.path in ("/health", "/old"):
			return self.reply(200, {})
		if SESSIONS.get(jar.get("sid")) is None:
			return self.reply(401, {})
		if self.path.startswith("/items/"):
			return self.reply(500, {"error": "planted"})
		if self.path == "/paid":
			return self.reply(200, {"report": "served to anyone signed in"})
		self.reply(404, {})
	def not_allowed(self):
		self.reply(405, {}, [("Allow", "GET")])
	do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_TRACE = not_allowed
	def log_message(self, *args):
		pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
"""
OK = {"200": {"description": "ok", "content": {"application/json": {"schema": {"type": "object"}}}}}
SIGNED_IN = OK | {"401": {"description": "signed out"}}
BASE_SCHEMA = {"openapi": "3.0.3", "info": {"title": "fixture", "version": "1"}, "paths": {"/old": {"get": {"operationId": "old", "responses": OK}}}}
HEAD_SCHEMA = BASE_SCHEMA | {"paths": BASE_SCHEMA["paths"] | {
	"/items/{item_id}": {"get": {"operationId": "item", "responses": SIGNED_IN,
		"parameters": [{"name": "item_id", "in": "path", "required": True, "schema": {"type": "integer"}}]}},
	"/paid": {"get": {"operationId": "paid", "responses": SIGNED_IN}},
}}


def test_delta_lists_new_changed_and_removed_operations_and_ignores_prose():
	base = {"paths": {
		"/a": {"get": {"responses": OK, "description": "old words"}},
		"/b": {"post": {"requestBody": {"$ref": "#/components/schemas/B"}}},
		"/c": {"delete": {}},
		"/d": {"get": {"parameters": [{"name": "q", "in": "query"}]}},
	}, "components": {"schemas": {"B": {"type": "object"}}}}
	head = {"paths": {
		"/a": {"get": {"responses": OK, "description": "new words"}},
		"/b": {"post": {"requestBody": {"$ref": "#/components/schemas/B"}}},
		"/d": {"get": {"parameters": [{"name": "q", "in": "query", "required": True}]}},
		"/e": {"put": {}},
	}, "components": {"schemas": {"B": {"type": "object", "required": ["name"]}}}}
	got = {(o.kind, o.name) for o in apifuzz.delta(base, head)}
	assert got == {("changed", "POST /b"), ("changed", "GET /d"), ("new", "PUT /e"), ("removed", "DELETE /c")}


@pytest.fixture
def fuzz_api(machine):
	remote = Remote(machine.root, "acme/api", 1)
	(remote.dir / "server.py").write_text(API)
	(remote.dir / "openapi.yaml").write_text(json.dumps(BASE_SCHEMA))
	remote.base = remote.commit("base")
	(remote.dir / "openapi.yaml").write_text(json.dumps(HEAD_SCHEMA))
	remote.head = remote.commit("v2")

	def openapi(cfg):
		cfg["adapters"] = ["openapi_only"]
		cfg["entry"] = "openapi.yaml"
		cfg["build"]["processes"]["web"]["cmd"] = f"python3 server.py ${{PORT}} {machine.password}"

	login_app(machine, openapi)
	machine.github["prs"]["acme/api#1"] = remote.pr()
	return machine


@needs("schemathesis")
async def test_schemathesis_fuzzes_only_new_operations_and_flags_a_server_error_and_a_paid_route(fuzz_api):
	assert (await fuzz_api.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}]}))["ok"]
	assert (await fuzz_api.call("build_up", {"run": "acme-api1-r1"}))["ok"]
	out = await fuzz_api.call("run_schemathesis", {"run": "acme-api1-r1", "budget": 5, "paid_ops": ["GET /paid"], "actor": "owner"})
	assert out["ok"], out
	data = out["data"]
	assert data["fuzzed"] == ["GET /items/{item_id}", "GET /paid"]
	assert data["actors"] == {"primary": "owner", "free": "free-owner", "other": "other-owner"}
	found = {(c["operation"], c["check"].split(" ")[0], c["area"]): c for c in data["candidates"]}
	assert ("GET /items/{item_id}", "ST101", "code") in found, (Path(data["folder"]) / "run.log").read_text()[-3000:]
	paid = found[("GET /paid", "ST901", "security")]
	assert "no_plan_refusal" in paid["check"] and "the free actor got 200" in paid["detail"] and paid["reproduce"].startswith("curl -X GET")
	assert not any(op == "GET /old" for op, _, _ in found)
	run = registry.get("acme-api1-r1")
	assert not list((run.folder / "secrets").glob("schemathesis-*")), "the actors' session file outlives the run"
	sessions = [v for v in secrets.known(run, load_workspace("acme")) if v.startswith("sid=")]
	written = {p: p.read_bytes().decode(errors="replace") for p in Path(data["folder"]).rglob("*") if p.is_file()}
	leaks = [str(p) for p, text in written.items() if DEV_PASSWORD in text or any(s.split("=", 1)[1] in text for s in sessions)]
	assert sessions and not leaks, leaks


async def test_schemathesis_says_nothing_to_fuzz_when_no_operation_changed(fuzz_api):
	remote_head = fuzz_api.github["prs"]["acme/api#1"]
	remote_head["base_sha"] = remote_head["head_sha"]
	assert (await fuzz_api.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}]}))["ok"]
	assert (await fuzz_api.call("build_up", {"run": "acme-api1-r1"}))["ok"]
	out = await fuzz_api.call("run_schemathesis", {"run": "acme-api1-r1"})
	assert out["ok"] and out["data"]["nothing_to_fuzz"] and out["data"]["fuzzed"] == [], out


# --- ux_grid

PAGES = {
	"/": '<!doctype html><html lang="en"><head><title>Home</title><link rel="icon" href="data:,"></head><body><main><h1>Home</h1><p>Fits.</p></main></body></html>',
	"/wide": '<!doctype html><html lang="en"><head><title>Wide</title><link rel="icon" href="data:,"></head><body><main><h1>Wide</h1>'
	'<div style="width:600px">a fixed-width table</div><img src="/missing.png"></main><script>console.error("planted error")</script></body></html>',
}
WEB = f"""import http.server, sys
PAGES = {PAGES!r}
class H(http.server.BaseHTTPRequestHandler):
	def do_GET(self):
		page = PAGES.get(self.path)
		data = (page or "not found").encode()
		self.send_response(200 if page else 404)
		self.send_header("Content-Type", "text/html")
		self.send_header("Content-Length", str(len(data)))
		self.end_headers()
		self.wfile.write(data)
	def log_message(self, *args):
		pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
"""
ROUTES = "ux_routes:\n  - path: /\n  - path: /wide\n  - path: /items/{item_id}\n"


@pytest.fixture
def web(machine):
	remote = Remote(machine.root, "acme/web", 2)
	(remote.dir / "server.py").write_text(WEB)
	(remote.dir / ".gatekeeper" / "profile").mkdir(parents=True)
	(remote.dir / ".gatekeeper" / "profile" / "ux-routes.yml").write_text(ROUTES)
	remote.head = remote.commit("pages")

	def change(cfg):
		cfg["build"] = {"build": "true", "processes": {"web": {"cmd": "python3 server.py ${PORT}", "health_path": "/"}}}
		cfg["ux"]["viewports"] = [320, 1440]
		cfg["ux"]["dark_mode"] = False

	edit(machine, "web", change)
	machine.github["prs"]["acme/web#2"] = remote.pr()
	return machine


async def built_web(env):
	assert (await env.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/web", "number": 2}]}))["ok"]
	assert (await env.call("build_up", {"run": "acme-web2-r1"}))["ok"]


@needs("node", "playwright", "chromium")
async def test_ux_grid_flags_the_planted_overflow_console_error_failed_request_and_axe_violation(web):
	await built_web(web)
	out = await web.call("ux_grid", {"run": "acme-web2-r1"})
	assert out["ok"], out
	data, flags = out["data"], out["data"]["flags"]
	assert data["pages"] == ["/", "/wide"] and data["skipped"] == ["/items/{item_id}"] and data["actor"] == "anon"
	assert data["shots"] == 4
	assert [f.split(":")[0] for f in flags["overflow"]] == ["wide/light/w320.png"], flags
	assert [f.split(":")[0] for f in flags["console"]] == ["wide/light/w320.png", "wide/light/w1440.png"]
	assert all("planted error" in f for f in flags["console"])
	assert all("404 GET /missing.png" in f for f in flags["failed_requests"]) and len(flags["failed_requests"]) == 2
	assert len(flags["axe"]) == 1 and flags["axe"][0].startswith("/wide light w1440") and "image-alt" in flags["axe"][0], flags["axe"]
	folder = Path(data["folder"])
	assert (folder / "root" / "light" / "w320.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
	assert "Overflow (1)" in (folder / "index.md").read_text()


async def test_ux_grid_refuses_a_frontend_that_is_not_up(web):
	await built_web(web)
	out = await web.call("ux_grid", {"run": "acme-web2-r1", "side": "base"})
	assert out["refusal"]["code"] == "bad_state" and "build_up with side=base" in out["summary"], out


@needs("node")
async def test_ux_grid_and_bombadil_take_their_tools_from_the_cache_and_refuse_a_tampered_one(web, monkeypatch):
	await built_web(web)
	pin_then_tamper(web, monkeypatch, "playwright")
	out = await web.call("ux_grid", {"run": "acme-web2-r1"})
	assert out["refusal"]["code"] == "checksum_failed" and "GATEKEEPER_PLAYWRIGHT" in out["summary"], out
	config = web.config_path("web")
	data = yaml.safe_load(config.read_text())
	data["tools"]["bombadil"] = "always"
	config.write_text(yaml.safe_dump(data))
	pin_then_tamper(web, monkeypatch, "bombadil")
	out = await web.call("run_bombadil", {"run": "acme-web2-r1", "backend": "scratch:x"})
	assert out["refusal"]["code"] == "checksum_failed" and "GATEKEEPER_BOMBADIL" in out["summary"], out


async def test_schemathesis_takes_its_tool_from_the_cache_and_refuses_a_tampered_one(fuzz_api, monkeypatch):
	assert (await fuzz_api.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}]}))["ok"]
	assert (await fuzz_api.call("build_up", {"run": "acme-api1-r1"}))["ok"]
	pin_then_tamper(fuzz_api, monkeypatch, "schemathesis")
	out = await fuzz_api.call("run_schemathesis", {"run": "acme-api1-r1", "budget": 5})
	assert out["refusal"]["code"] == "checksum_failed" and "GATEKEEPER_SCHEMATHESIS" in out["summary"], out


# --- run_bombadil

def free_port():
	with socket.socket() as s:
		s.bind(("127.0.0.1", 0))
		return s.getsockname()[1]


def test_cookie_proxy_adds_the_session_keeps_the_browsers_cookies_and_keeps_redirects_on_itself():
	seen = {}

	class Upstream(http.server.BaseHTTPRequestHandler):
		def do_GET(self):
			seen["cookie"] = self.headers.get("Cookie")
			self.send_response(302 if self.path == "/go" else 200)
			self.send_header("Location", f"http://127.0.0.1:{up.server_port}/next")
			self.send_header("Content-Length", "2")
			self.end_headers()
			self.wfile.write(b"ok")

		def log_message(self, *args):
			pass

	up = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
	threading.Thread(target=up.serve_forever, daemon=True).start()
	try:
		with bombadil.cookie_proxy(up.server_port, free_port(), "sid=server-held") as origin:
			req = urllib.request.Request(origin + "/page", headers={"Cookie": "theme=dark; sid=from-browser"})
			with urllib.request.urlopen(req, timeout=5) as resp:
				assert resp.read() == b"ok"
			assert bombadil.jar(seen["cookie"]) == {"theme": "dark", "sid": "server-held"}

			class Keep(urllib.request.HTTPRedirectHandler):
				def redirect_request(self, *args):
					return None

			with pytest.raises(urllib.error.HTTPError) as moved:
				urllib.request.build_opener(Keep).open(origin + "/go", timeout=5)
			assert moved.value.headers["Location"] == f"{origin}/next"
	finally:
		up.shutdown()
		up.server_close()


async def test_bombadil_is_off_unless_the_frontend_config_turns_it_on(web):
	await built_web(web)
	out = await web.call("run_bombadil", {"run": "acme-web2-r1", "backend": "scratch:x"})
	assert out["refusal"]["code"] == "not_configured" and "tools.bombadil" in out["summary"], out


FE_ECHO = """import http.server, json, os, sys
class H(http.server.BaseHTTPRequestHandler):
	def do_GET(self):
		data = json.dumps({"cookie": self.headers.get("Cookie"), "api": os.environ.get("API_ORIGIN")}).encode()
		self.send_response(200)
		self.send_header("Content-Length", str(len(data)))
		self.end_headers()
		self.wfile.write(data)
	def log_message(self, *args):
		pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
"""
# Stands in for the binary: records its argv and what the page served through the proxy, and reports one violation.
FAKE = """#!/usr/bin/env python3
import json, sys, urllib.request
record = {record!r}
if sys.argv[1] == "trace":
	print(json.dumps({{"index": 0, "metadata": {{"state": {{"url": "http://127.0.0.1:1/home"}}, "violations": [{{"name": "noHorizontalOverflow", "violation": {{}}}}]}}}}))
	sys.exit(0)
url = sys.argv[-2]
page = urllib.request.urlopen(url, timeout=10).read().decode()
open(record, "w").write(json.dumps({{"argv": sys.argv, "page": json.loads(page)}}))
open(sys.argv[sys.argv.index("--output-path") + 1], "w").write("trace")
sys.exit(2)
"""


@pytest.fixture
def stack(machine, web):
	api = Remote(machine.root, "acme/api", 1)
	(api.dir / "server.py").write_text(LOGIN_SERVER)
	api.head = api.commit("auth")
	webdir = machine.root / "remotes" / "acme" / "web"
	(webdir / "server.py").write_text(FE_ECHO)
	git("add", ".", cwd=webdir)
	git("commit", "-q", "-m", "echo", cwd=webdir)
	head = git("rev-parse", "HEAD", cwd=webdir)
	git("update-ref", "refs/pull/2/head", head, cwd=webdir)
	machine.github["prs"]["acme/web#2"]["head_sha"] = head

	def with_db(cfg):
		cfg["services"] = [{"name": "postgres", "image": IMAGE}]
		cfg["db"] = {"migrate": "psql -X -q -c 'CREATE TABLE t (id int)'", "seed": {"strategy": "command", "command": "psql -X -q -c 'INSERT INTO t VALUES (1)'"}}

	login_app(machine, with_db)

	def fe(cfg):
		cfg["build"]["env"] = {"API_ORIGIN": "${URL:api}"}

	edit(machine, "web", fe)
	config = machine.config_path("web")
	data = yaml.safe_load(config.read_text())
	data["tools"]["bombadil"] = "always"
	config.write_text(yaml.safe_dump(data))
	machine.github["prs"]["acme/api#1"] = api.pr()
	return machine


@pytest.mark.skipif(not DOCKER, reason="needs a running docker")
@needs("chromium")
async def test_bombadil_explores_a_scratch_frontend_on_the_scratch_backend_with_no_cookie_on_its_command_line(stack):
	fake = stack.root / "fakebin" / "bombadil"
	record = stack.root / "bombadil-record.json"
	fake.parent.mkdir()
	fake.write_text(FAKE.format(record=str(record)))
	fake.chmod(0o755)
	stack.vars["GATEKEEPER_BOMBADIL"] = str(fake)
	run_id = "acme-api1-web2-r1"
	assert (await stack.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}, {"repo": "acme/web", "number": 2}]}))["ok"]
	assert (await stack.call("build_up", {"run": run_id}))["ok"]
	head_be = await stack.call("run_bombadil", {"run": run_id, "backend": "api"})
	assert head_be["refusal"]["code"] == "bad_input" and "scratch_up" in head_be["summary"]
	scratch = await stack.call("scratch_up", {"run": run_id, "repo": "acme/api", "tag": "bomb"})
	assert scratch["ok"], scratch
	out = await stack.call("run_bombadil", {"run": run_id, "backend": "scratch:bomb", "seconds": 10, "actor": "owner"})
	assert out["ok"], out
	seen = json.loads(record.read_text())
	session = json.loads((registry.get(run_id).folder / "secrets" / "session-scratch_bomb-owner").read_text())
	sid = session["parts"][0]
	assert f"sid={sid}" in seen["page"]["cookie"], "the proxy did not hand the app the actor's session"
	assert not any(sid in arg for arg in seen["argv"]), "the session reached bombadil's command line"
	assert seen["page"]["api"] == scratch["data"]["urls"]["web"], "the scratch frontend does not call the scratch backend"
	assert out["data"]["candidates"] == [{"id": "BOMB-1", "property": "noHorizontalOverflow", "area": "ux", "states": 1, "first_state": 0, "paths": ["/home"]}]
	assert not [k for k in procs.live(run_id) if k.startswith("scratch.bombadil.")], "the scratch frontend outlived the run"


@pytest.mark.skipif(not DOCKER, reason="needs a running docker")
@needs("bombadil", "chromium")
async def test_real_bombadil_explores_the_scratch_frontend(stack):
	run_id = "acme-api1-web2-r1"
	assert (await stack.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}, {"repo": "acme/web", "number": 2}]}))["ok"]
	assert (await stack.call("build_up", {"run": run_id}))["ok"]
	assert (await stack.call("scratch_up", {"run": run_id, "repo": "acme/api", "tag": "bomb"}))["ok"]
	out = await stack.call("run_bombadil", {"run": run_id, "backend": "scratch:bomb", "seconds": 15})
	assert out["ok"] and out["data"]["states"] > 0, out
