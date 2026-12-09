"""Builds and servers of a run, from local git remotes, with a tiny server that reports its own env."""

import fcntl
import json
import os
import signal
import subprocess
import urllib.request

import pytest
import yaml
from test_db import DOCKER, IMAGE

from gatekeeper_tools import procs, registry, services
from gatekeeper_tools.model import ProcRow, RunState

RUN = "acme-api1-web2-r1"
SERVER = """import http.server, json, os, sys
class H(http.server.BaseHTTPRequestHandler):
	def do_GET(self):
		keys = ("PGDATABASE", "FLAG", "VENDOR_KEY", "API_ORIGIN")
		body = json.dumps({k: os.environ.get(k) for k in keys} | {"version": open("version.txt").read().strip()}).encode()
		self.send_response(200)
		self.end_headers()
		self.wfile.write(body)
	def log_message(self, *args):
		pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
"""
APP = {"cmd": "python3 server.py ${PORT}", "health_path": "/health"}


def git(*args, cwd):
	return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class Remote:
	"""A local stand-in for a GitHub repo: refs/heads/main is the base, refs/pull/<n>/head the PR."""

	def __init__(self, root, slug, number):
		self.dir, self.number = root / "remotes" / slug, number
		self.dir.mkdir(parents=True)
		git("init", "-q", "-b", "main", cwd=self.dir)
		git("config", "user.email", "t@t", cwd=self.dir)
		git("config", "user.name", "t", cwd=self.dir)
		(self.dir / "server.py").write_text(SERVER)
		self.base = self.commit("base")
		self.head = self.commit("v1")

	def commit(self, version):
		(self.dir / "version.txt").write_text(version)
		git("add", ".", cwd=self.dir)
		git("commit", "-q", "-m", version, cwd=self.dir)
		sha = git("rev-parse", "HEAD", cwd=self.dir)
		git("update-ref", f"refs/pull/{self.number}/head", sha, cwd=self.dir)
		if version == "base":
			git("branch", "-f", "base-branch", sha, cwd=self.dir)
		return sha

	def pr(self):
		return {"head_sha": self.head, "base_sha": self.base, "head_ref": "feature", "base_ref": "base-branch", "author": "dev"}


def edit(env, repo, change):
	path = env.config_path(repo)
	data = yaml.safe_load(path.read_text())
	change(next(iter(data["apps"].values())))
	path.write_text(yaml.safe_dump(data))


@pytest.fixture
def pair(env, monkeypatch):
	env.vars["GATEKEEPER_GIT_REMOTE"] = str(env.root / "remotes" / "{slug}")
	for key, value in env.vars.items():
		monkeypatch.setenv(key, value)
	env.api, env.web = Remote(env.root, "acme/api", 1), Remote(env.root, "acme/web", 2)

	def api(app):
		app.pop("db")
		app.pop("services")
		app["build"] = {"build": "true", "env": {"VENDOR_KEY": "k"}, "processes": {"web": APP}}
		app["scratch"] = {"env_set": {"FLAG": "on"}, "env_blank": ["VENDOR_KEY"]}

	def web(app):
		app["build"] = {"build": 'test "$API_ORIGIN" = "${URL:api}"', "env": {"API_ORIGIN": "${URL:api}"}, "processes": {"web": APP}}

	edit(env, "api", api)
	edit(env, "web", web)
	env.github["prs"]["acme/api#1"] = env.api.pr()
	env.github["prs"]["acme/web#2"] = env.web.pr()
	yield env
	for row in registry.procs(RUN):
		procs.stop(row, [], grace=2)
	services.down()


async def up(env, **args):
	out = await env.call("build_up", {"run": RUN, **args})
	assert out["ok"], out
	return out["data"]


def get(url):
	with urllib.request.urlopen(url, timeout=5) as resp:
		return json.loads(resp.read())


async def test_build_up_starts_backend_first_and_hands_its_url_to_the_frontend(pair):
	assert (await pair.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}, {"repo": "acme/web", "number": 2}]}))["ok"]
	data = await up(pair)
	api, web = data["apps"]["api.backend"], data["apps"]["web.frontend"]
	assert get(web["url"] + "/")["API_ORIGIN"] == api["url"]
	assert get(api["url"] + "/")["version"] == "v1"
	assert registry.get(RUN).state == RunState.built
	report = await pair.call("health", {"run": RUN})
	assert report["data"]["pass"], report
	assert {c["name"] for c in report["data"]["checks"]} == {"proc-head.api.backend.web", "proc-head.web.frontend.web"}


async def test_a_killed_server_is_reaped_and_started_again_without_a_rebuild(pair):
	assert (await pair.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}, {"repo": "acme/web", "number": 2}]}))["ok"]
	await up(pair)
	same = await up(pair)
	assert not any(a["rebuilt"] for a in same["apps"].values()) and same["reaped"] == []
	killed = next(r for r in registry.procs(RUN) if r.kind == "head.api.backend.web")
	os.killpg(killed.pgid, signal.SIGKILL)
	report = await pair.call("health", {"run": RUN})
	assert report["data"]["pass"] is False and "proc-head.api.backend.web: exited" in report["summary"]
	again = await up(pair)
	assert again["reaped"] == ["head.api.backend.web"]
	assert not again["apps"]["api.backend"]["rebuilt"]
	assert get(again["apps"]["api.backend"]["url"] + "/")["version"] == "v1"


def test_a_reused_pid_is_not_taken_for_the_recorded_process():
	me = os.getpgid(0)
	assert procs.alive(ProcRow(run="r", kind="k", pgid=me, lstart=procs.lstart(me), port=None, log="-"))
	assert not procs.alive(ProcRow(run="r", kind="k", pgid=me, lstart="Thu Jan  1 00:00:00 1970", port=None, log="-"))


async def test_build_refuses_when_every_heavy_slot_is_held(pair):
	pair.vars["GATEKEEPER_HEAVY_SLOTS"] = "1"
	assert (await pair.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}, {"repo": "acme/web", "number": 2}]}))["ok"]
	slot = pair.root / "home" / "locks" / "slot0"
	slot.parent.mkdir(parents=True, exist_ok=True)
	with slot.open("a+") as held:
		fcntl.flock(held, fcntl.LOCK_EX)
		held.write("pid 1 another review")
		held.flush()
		out = await pair.call("build_up", {"run": RUN})
	assert out["refusal"]["code"] == "busy" and "another review" in out["summary"]


async def test_build_move_serves_the_pushed_head(pair):
	assert (await pair.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}, {"repo": "acme/web", "number": 2}]}))["ok"]
	await up(pair)
	assert (await pair.call("build_move", {"run": RUN}))["data"]["moved"] == []
	old, pair.api.head = pair.api.head, pair.api.commit("v2")
	pair.github["prs"]["acme/api#1"] = pair.api.pr()
	pair.github["compares"][f"acme/api:{old}...{pair.api.head}"] = {
		"status": "ahead", "commits": [{"sha": pair.api.head, "parents": 1}], "files": [{"path": "version.txt", "changes": 2}],
	}
	checked = await pair.call("head_check", {"run": RUN})
	assert checked["ok"], checked
	moved = await pair.call("build_move", {"run": RUN})
	assert moved["data"]["moved"] == ["acme/api"], moved
	assert get(moved["data"]["apps"]["api.backend"]["url"] + "/")["version"] == "v2"
	assert not moved["data"]["apps"]["web.frontend"]["rebuilt"]


@pytest.mark.skipif(not DOCKER, reason="needs a running docker")
async def test_scratch_server_gets_its_own_db_and_the_scratch_env(pair):
	def with_db(app):
		app["services"] = [{"name": "postgres", "image": IMAGE}]
		app["db"] = {"migrate": "psql -X -q -c 'CREATE TABLE t (id int)'", "seed": {"strategy": "command", "command": "psql -X -q -c 'INSERT INTO t VALUES (1)'"}}

	edit(pair, "api", with_db)
	assert (await pair.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}, {"repo": "acme/web", "number": 2}]}))["ok"]
	await up(pair)
	run = registry.get(RUN)
	out = await pair.call("scratch_up", {"run": RUN, "repo": "acme/api", "tag": "gate", "env_set": True, "env_blank": True})
	assert out["ok"], out
	seen = get(out["data"]["urls"]["web"] + "/")
	assert seen == {"PGDATABASE": run.db("scratch_gate"), "FLAG": "on", "VENDOR_KEY": "", "API_ORIGIN": None, "version": "v1"}
	again = await pair.call("scratch_up", {"run": RUN, "repo": "acme/api", "tag": "gate"})
	assert again["refusal"]["code"] == "busy"
	down = await pair.call("scratch_down", {"run": RUN, "tag": "gate"})
	assert down["data"]["stopped"] == ["scratch.gate.api.backend.web"] and "api.backend" in down["summary"]
