"""http_as and run_script against a tiny server with a login route, through the real stdio server."""

import hashlib
import json
from pathlib import Path

import pytest
from test_build import Remote, edit
from test_db import DOCKER, IMAGE

from gatekeeper_tools import procs, registry, secrets, services
from gatekeeper_tools.config import load_workspace

RUN = "acme-api1-r1"
DEV_PASSWORD = "dev-pw-for-tests"
TRACK = hashlib.sha256(b"track").hexdigest()  # the server computes it too, so its source never holds the value
SERVER = """import hashlib, http.server, json, os, secrets, sys
SESSIONS, LOGINS = {}, [0]
def password_ok(pw):
	if os.environ.get("PW_FILE"):
		return pw == open(os.environ["PW_FILE"]).read().strip()
	return hashlib.sha256(pw.encode()).hexdigest() == open("pwhash").read().strip()
class H(http.server.BaseHTTPRequestHandler):
	def reply(self, status, body, headers=()):
		data = body.encode()
		self.send_response(status)
		for k, v in headers:
			self.send_header(k, v)
		self.send_header("Content-Length", str(len(data)))
		self.end_headers()
		self.wfile.write(data)
	def do_POST(self):
		fields = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
		if self.path != "/login" or not fields["email"].endswith("@acme.test") or not password_ok(fields["password"]):
			return self.reply(401, "bad login")
		sid = secrets.token_hex(16)
		SESSIONS[sid] = fields["email"]
		LOGINS[0] += 1
		print(f"login {fields['email']} sid={sid}", file=sys.stderr, flush=True)
		self.reply(200, "{}", [("Set-Cookie", f"sid={sid}; HttpOnly; Path=/")])
	def do_GET(self):
		if self.path == "/health":
			return self.reply(200, "ok")
		if self.path == "/big":
			return self.reply(200, "x" * 5000 + "END")
		if self.path == "/expire":
			SESSIONS.clear()
			return self.reply(200, "expired")
		if self.path == "/track":
			return self.reply(200, "tracked", [("Set-Cookie", f"track={hashlib.sha256(b'track').hexdigest()}; Path=/")])
		if self.path == "/away":
			return self.reply(302, "", [("Location", "http://evil.test/")])
		jar = dict(p.strip().split("=", 1) for p in self.headers.get("Cookie", "").split(";") if "=" in p)
		user = SESSIONS.get(jar.get("sid"))
		if user is None:
			return self.reply(401, "who are you")
		self.reply(200, json.dumps({"user": user, "logins": LOGINS[0], "cookie": self.headers["Cookie"]}))
	def log_message(self, *args):
		pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
"""
ME = """import json, os, urllib.request
base = json.loads(os.environ["GK_URLS"])["api"]
name, value = os.environ["GK_AUTH"].split(": ", 1)
print(urllib.request.urlopen(urllib.request.Request(base + "/me", headers={name: value})).read().decode())
print(os.environ["GK_AUTH"])
"""


@pytest.fixture
def api(env, monkeypatch):
	"""The acme api as a login-checking server, its actors logging in with the dev password file."""
	env.vars["GATEKEEPER_GIT_REMOTE"] = str(env.root / "remotes" / "{slug}")
	for key, value in env.vars.items():
		monkeypatch.setenv(key, value)
	remote = Remote(env.root, "acme/api", 1)
	(remote.dir / "server.py").write_text(SERVER)
	remote.head = remote.commit("auth")
	password = env.root / "dev-password"
	password.write_text(DEV_PASSWORD + "\n")
	password.chmod(0o600)
	env.machine["dev_password_file"] = str(password)

	def app(cfg):
		cfg.pop("db")
		cfg.pop("services")
		cfg["build"] = {"build": "true", "env": {"PW_FILE": str(password)}, "processes": {"web": {"cmd": "python3 server.py ${PORT}", "health_path": "/health"}}}
		cfg["auth"] = {"kind": "session_cookie", "login": {"path": "/login"}, "password": "dev_password_file"}

	edit(env, "api", app)
	env.github["prs"]["acme/api#1"] = remote.pr()
	yield env
	for row in registry.procs(RUN):
		procs.stop(row, [], grace=2)
	services.down()


async def built(env):
	assert (await env.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}]}))["ok"]
	out = await env.call("build_up", {"run": RUN})
	assert out["ok"], out
	return registry.get(RUN)


async def http(env, **args):
	return await env.call("http_as", {"run": RUN, "method": "GET", **args})


def body(out) -> str:
	return Path(out["artifacts"][0]["path"]).read_text().split("\n\n", 1)[1]


async def test_http_as_refuses_anything_but_the_runs_own_servers(api):
	await built(api)
	for path in ("//evil.test/x", "http://169.254.169.254/latest/meta-data/", "/x@evil.test", "evil.test/x"):
		out = await http(api, actor="anon", path=path)
		assert out["refusal"]["code"] == "bad_input", (path, out)
	unknown = await http(api, actor="anon", path="/health", target="staging")
	assert unknown["refusal"]["code"] == "not_found" and "api.backend" in unknown["summary"]
	stranger = await http(api, actor="nobody", path="/health")
	assert stranger["refusal"]["code"] == "bad_input" and "owner" in stranger["summary"]
	away = await http(api, actor="anon", path="/away")
	assert away["data"]["status"] == 302 and ["Location", "http://evil.test/"] in away["data"]["headers"]


async def test_a_body_over_4000_characters_is_written_in_full(api):
	run = await built(api)
	out = await http(api, actor="anon", path="/big")
	art = out["artifacts"][0]
	assert Path(art["path"]).parent == run.folder / "http"
	assert body(out) == "x" * 5000 + "END"
	assert art["bytes"] > 5000 and len(art["preview"]) <= 1500


async def test_an_actor_logs_in_once_and_again_after_a_401(api):
	run = await built(api)
	first = await http(api, actor="owner", path="/me")
	assert first["data"]["status"] == 200 and json.loads(body(first))["user"] == "owner@acme.test"
	cached = await http(api, actor="owner", path="/me")
	assert json.loads(body(cached))["logins"] == 1 and not cached["data"]["relogged"]
	assert (await http(api, actor="anon", path="/expire"))["data"]["status"] == 200
	again = await http(api, actor="owner", path="/me", target="api.backend")
	assert again["data"]["status"] == 200 and again["data"]["relogged"]
	assert json.loads(body(again))["logins"] == 2
	assert (run.folder / "secrets" / "session-api.backend-owner").stat().st_mode & 0o777 == 0o600


async def test_no_cookie_or_password_lands_in_a_file_but_the_session_file(api):
	run = await built(api)
	assert (await http(api, actor="owner", path="/me"))["data"]["status"] == 200
	tracked = await http(api, actor="anon", path="/track")
	assert ["Set-Cookie", "[hidden]"] in tracked["data"]["headers"]
	proofs = run.folder / "proofs" / "security"
	proofs.mkdir(parents=True)
	(proofs / "me.py").write_text(ME)
	ran = await api.call("run_script", {"run": RUN, "area": "security", "script": "me.py", "actor": "owner"})
	assert ran["data"]["exit"] == 0, ran
	assert "owner@acme.test" in ran["artifacts"][0]["preview"] and "Cookie: [hidden]" in ran["artifacts"][0]["preview"]
	session_file = run.folder / "secrets" / "session-api.backend-owner"
	sid = json.loads(session_file.read_text())["parts"][0]
	hide = secrets.known(run, load_workspace("acme"))
	for row in registry.procs(RUN):
		procs.stop(row, hide, grace=2)
	assert "login owner@acme.test [hidden]" in (run.folder / "logs" / "head.api.backend.web.log").read_text()
	for path in run.folder.rglob("*"):
		if path.is_file() and path != session_file:
			data = path.read_bytes()
			assert not any(s.encode() in data for s in (sid, TRACK, DEV_PASSWORD)), path


async def test_run_script_runs_only_proof_scripts_aimed_at_the_run(api):
	run = await built(api)
	proofs = run.folder / "proofs" / "security"
	proofs.mkdir(parents=True)
	(run.folder / "outside.py").write_text("print('outside')")
	(proofs / "link.py").symlink_to(run.folder / "outside.py")
	(proofs / "evil.py").write_text("import urllib.request\nurllib.request.urlopen('https://evil.test/x')\n")
	(proofs / "port.sh").write_text("curl http://127.0.0.1:1/\n")
	(proofs / "creds.py").write_text(f"print('http://127.0.0.1:{run.ports[12]}@evil.test/')\n")
	for script in ("../../outside.py", "link.py", "evil.py", "port.sh", "creds.py", "missing.py"):
		out = await api.call("run_script", {"run": RUN, "area": "security", "script": script})
		assert out["refusal"]["code"] == "bad_input", (script, out)
	(proofs / "me.py").write_text(ME)
	ran = await api.call("run_script", {"run": RUN, "area": "security", "script": "me.py", "actor": "member"})
	assert ran["ok"] and ran["data"]["exit"] == 0, ran
	out = Path(ran["artifacts"][0]["path"])
	assert out.parent == proofs / "out" and '"user": "member@acme.test"' in out.read_text()


@pytest.mark.skipif(not DOCKER, reason="needs a running docker")
async def test_the_run_password_reaches_the_seed_by_env_only(api):
	seed = (
		"python3 -c \"import hashlib, os; open('pwhash', 'w').write(hashlib.sha256(os.environ['GATEKEEPER_ACTOR_PASSWORD'].encode()).hexdigest())\""
		' && echo "seeded with $GATEKEEPER_ACTOR_PASSWORD"'
	)

	def with_db(cfg):
		cfg["services"] = [{"name": "postgres", "image": IMAGE}]
		cfg["db"] = {"migrate": "true", "seed": {"strategy": "command", "command": seed}}
		cfg["auth"]["password"] = "run"
		cfg["build"]["env"] = {}

	edit(api, "api", with_db)
	run = await built(api)
	me = await http(api, actor="viewer", path="/me")
	assert me["data"]["status"] == 200, me
	password = (run.folder / "secrets" / "actor_password").read_text()
	log = (run.folder / "logs" / f"seed-{run.db('main')}.log").read_text()
	assert "seeded with [hidden]" in log and password not in log
