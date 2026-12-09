"""setup_validate: the smoke run of one repo's profile, through the real stdio server, a local git remote and Docker Postgres."""

import json
from pathlib import Path

import pytest
from test_build import Remote, edit
from test_db import DOCKER, IMAGE

from gatekeeper_tools import procs, registry, services
from gatekeeper_tools.model import RunState

pytestmark = pytest.mark.skipif(not DOCKER, reason="needs a running docker")

DEV_PASSWORD = "dev-pw-for-smoke"
SERVER = """import http.server, json, os, secrets, subprocess, sys
PASSWORD = open(os.environ["PW_FILE"]).read().strip()
SESSIONS = {}
class H(http.server.BaseHTTPRequestHandler):
	def reply(self, status, body="{}", headers=()):
		data = body.encode()
		self.send_response(status)
		for k, v in headers:
			self.send_header(k, v)
		self.send_header("Content-Length", str(len(data)))
		self.end_headers()
		self.wfile.write(data)
	def do_POST(self):
		fields = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
		if self.path == "/signup":
			sql = "INSERT INTO users VALUES (:'email');"
			done = subprocess.run(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-v", f"email={fields['email']}"], input=sql.encode())
			return self.reply(201 if done.returncode == 0 else 500)
		if self.path != "/login":
			return self.reply(404, "no such path")
		if fields.get("password") != PASSWORD or not fields.get("email", "").endswith("@acme.test"):
			return self.reply(401, "bad login")
		if fields["email"].startswith("suspended@"):
			return self.reply(403, "suspended")
		sid = secrets.token_hex(16)
		SESSIONS[sid] = fields["email"]
		self.reply(200, "{}", [("Set-Cookie", f"sid={sid}; HttpOnly; Path=/")])
	def do_GET(self):
		if self.path == "/health":
			return self.reply(200, "ok")
		jar = dict(p.strip().split("=", 1) for p in self.headers.get("Cookie", "").split(";") if "=" in p)
		user = SESSIONS.get(jar.get("sid"))
		if user is None:
			return self.reply(401, "who are you")
		if self.path == "/api/projects/":
			gated = not os.environ.get("GATE_OFF")
			return self.reply(402 if gated and user.startswith("free-owner@") else 200, "[]")
		self.reply(404, "no such path")
	def log_message(self, *args):
		pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
"""
ROUTES = """routes:
  - {method: GET, path: /api/projects/, deps: [IsAuthenticated, HasActivePlan]}
  - {method: GET, path: /health}
"""
MIGRATE = "psql -X -q -v ON_ERROR_STOP=1 -c 'CREATE TABLE users (email text PRIMARY KEY)'"
SEED = "psql -X -q -v ON_ERROR_STOP=1 -c \"INSERT INTO users VALUES ('owner@acme.test'), ('free-owner@acme.test')\""
STEPS = ["config", "adapters", "run", "db", "seed", "build", "health", "login", "gate", "routes", "teardown"]


@pytest.fixture
def api(env, monkeypatch):
	"""The example acme api as a small login server on Postgres: actors log in with the dev password, free-owner gets 402 on the control."""
	env.vars["GATEKEEPER_GIT_REMOTE"] = str(env.root / "remotes" / "{slug}")
	for key, value in env.vars.items():
		monkeypatch.setenv(key, value)
	remote = Remote(env.root, "acme/api", 1)
	(remote.dir / "server.py").write_text(SERVER)
	(remote.dir / "routes.yml").write_text(ROUTES)
	remote.head = remote.commit("app")
	password = env.root / "dev-password"
	password.write_text(DEV_PASSWORD + "\n")
	password.chmod(0o600)
	env.machine["dev_password_file"] = str(password)

	def app(cfg):
		cfg["adapters"] = ["manual"]
		cfg["entry"] = "routes.yml"
		cfg["services"] = [{"name": "postgres", "image": IMAGE}]
		cfg["db"] = {"migrate": MIGRATE, "seed": {"strategy": "command", "command": SEED}}
		cfg["build"] = {"build": "true", "env": {"PW_FILE": str(password)}, "processes": {"web": {"cmd": "python3 server.py ${PORT}", "health_path": "/health"}}}
		cfg["auth"] = {"kind": "session_cookie", "login": {"path": "/login"}, "password": "dev_password_file"}

	edit(env, "api", app)
	env.github["prs"]["acme/api#1"] = remote.pr()
	yield env
	for run in registry.all_runs():
		for row in registry.procs(run.id):
			procs.stop(row, [], grace=2)
	services.down()


async def validate(env, **args) -> dict:
	out = await env.call("setup_validate", {"workspace": "acme", "repo": "acme/api", **args})
	assert out["ok"], out
	return out


def steps(out) -> dict[str, dict]:
	return {s["name"]: s for s in out["data"]["steps"]}


def assert_torn_down(out) -> None:
	run = out["data"]["run"]
	assert steps(out)["teardown"]["status"] == "ok", steps(out)["teardown"]
	assert registry.get(run).state == RunState.torn_down
	assert services.containers(run) == [] and registry.procs(run) == []


async def test_a_good_profile_passes_every_step_and_writes_the_report(api):
	out = await validate(api)
	by_name = steps(out)
	assert [s["name"] for s in out["data"]["steps"]] == STEPS
	assert {name: s["status"] for name, s in by_name.items()} == dict.fromkeys(STEPS, "ok"), out["data"]["steps"]
	assert out["data"]["passed"] and out["summary"] == "PASS 11 steps"
	assert out["data"]["run"] == "acme-api0-r1" and "main tip" in by_name["run"]["detail"]
	assert out["data"]["seed_rungs"] == {"backend": "configured (command)"}
	assert "suspended refused at login with 403" in by_name["login"]["detail"] and "owner 200" in by_name["login"]["detail"]
	assert "refused free-owner with 402" in by_name["gate"]["detail"]
	assert "2 routes via manual; auth 1, plan 1" in by_name["routes"]["detail"]
	report = Path(out["artifacts"][0]["path"])
	assert report.name == "validate-acme__api.json" and json.loads(report.read_text())["passed"] is True
	assert_torn_down(out)


async def test_a_wrong_migrate_command_stops_at_db_names_the_field_and_still_tears_down(api):
	edit(api, "api", lambda cfg: cfg["db"].update(migrate="psql -X -q -v ON_ERROR_STOP=1 -c 'CREATE TABLE'"))
	out = await validate(api, pr=1)
	by_name = steps(out)
	assert by_name["db"]["status"] == "fail" and by_name["db"]["field"] == "apps.backend.db.migrate", by_name["db"]
	assert "migrate exited" in by_name["db"]["detail"] and "empty database" in by_name["db"]["fix"]
	assert [by_name[n]["status"] for n in STEPS[4:10]] == ["skip"] * 6
	assert not out["data"]["passed"] and out["summary"].startswith("FAIL at step 4 db") and "apps.backend.db.migrate" in out["summary"]
	assert out["data"]["run"] == "acme-api1-r1"
	assert_torn_down(out)


async def test_a_wrong_login_path_stops_at_login_with_its_field(api):
	edit(api, "api", lambda cfg: cfg["auth"]["login"].update(path="/signin"))
	out = await validate(api)
	by_name = steps(out)
	assert [by_name[n]["status"] for n in STEPS[:7]] == ["ok"] * 7
	assert by_name["login"]["status"] == "fail" and by_name["login"]["field"] == "apps.backend.auth.login.path", by_name["login"]
	assert "got 404" in by_name["login"]["detail"]
	assert by_name["gate"]["status"] == by_name["routes"]["status"] == "skip"
	assert_torn_down(out)


async def test_a_failing_seed_climbs_to_sign_up_and_says_so(api):
	edit(api, "api", lambda cfg: cfg["db"].update(seed={"strategy": "command", "command": "false", "signup": {"path": "/signup"}}))
	out = await validate(api)
	by_name = steps(out)
	assert out["data"]["passed"], out["data"]["steps"]
	assert by_name["seed"]["status"] == "warn" and by_name["seed"]["field"] == "apps.backend.db.seed"
	assert out["data"]["seed_rungs"] == {"backend": "rung 3 (sign-up)"}
	assert [(a["rung"], a["ok"]) for a in out["data"]["seed_attempts"]] == [("configured (command)", False), ("rung 3 (sign-up)", True)]
	assert by_name["seed"]["detail"] == "backend: rung 3 (sign-up), 7 rows"
	assert by_name["login"]["status"] == "ok" and by_name["gate"]["status"] == "ok"
	assert DEV_PASSWORD not in Path(out["artifacts"][0]["path"]).read_text()
	assert_torn_down(out)


async def test_when_sign_up_fails_too_the_drafted_sql_seeds_and_is_marked_for_review(api):
	edit(api, "api", lambda cfg: cfg["db"].update(seed={"strategy": "command", "command": "false", "signup": {"path": "/register"}}))
	drafted = api.root / "clones" / "api" / ".gatekeeper" / "profile" / "seed" / "drafted.sql"
	drafted.parent.mkdir(parents=True)
	drafted.write_text("INSERT INTO users VALUES ('owner@acme.test'), ('member@acme.test'), ('free-owner@acme.test');\n")
	out = await validate(api)
	by_name = steps(out)
	attempts = out["data"]["seed_attempts"]
	assert [(a["rung"], a["ok"]) for a in attempts] == [("configured (command)", False), ("rung 3 (sign-up)", False), ("rung 4 (drafted SQL)", True)]
	assert "got 404" in attempts[1]["detail"]
	assert out["data"]["seed_rungs"] == {"backend": "rung 4 (drafted SQL)"} and by_name["seed"]["detail"] == "backend: rung 4 (drafted SQL), 3 rows"
	assert by_name["seed"]["status"] == "warn" and "review it line by line" in by_name["seed"]["fix"]
	assert out["data"]["passed"] and by_name["health"]["status"] == "ok"
	assert_torn_down(out)


async def test_no_seed_rung_left_fails_seed_with_every_attempt_named(api):
	edit(api, "api", lambda cfg: cfg["db"].update(seed={"strategy": "none"}))
	out = await validate(api)
	seed = steps(out)["seed"]
	assert seed["status"] == "fail" and seed["field"] == "apps.backend.db.seed"
	assert "configured (none): it ran, and every table is still empty" in seed["detail"] and "drafted.sql" in seed["fix"]
	assert steps(out)["build"]["status"] == "skip"
	assert_torn_down(out)


async def test_a_gate_that_is_off_is_tried_on_scratch_and_otherwise_fails_with_flag_candidates(api):
	edit(api, "api", lambda cfg: (cfg["build"]["env"].update(GATE_OFF="1"), cfg["scratch"].update(env_set={"GATE_OFF": ""})))
	on_scratch = steps(await validate(api))["gate"]
	assert on_scratch["status"] == "ok" and "the gate is on only with scratch.env_set" in on_scratch["detail"], on_scratch
	edit(api, "api", lambda cfg: cfg["scratch"].update(env_set={}))
	out = await validate(api)
	off = steps(out)["gate"]
	assert off["status"] == "fail" and off["field"] == "apps.backend.scratch.env_set", off
	assert off["detail"] == "the control GET /api/projects/ gave free-owner 200, not 402: the gate is off in this environment"
	assert "candidates in its env: GATE_OFF" in off["fix"]
	assert_torn_down(out)
