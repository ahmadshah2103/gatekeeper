"""run_tlc, run_hypothesis, run_semgrep and gate_check on toy inputs, through the real stdio server and real binaries.

Each test skips, naming what is missing, when its binary is not on this machine. The binaries reach the server's tool
cache as GATEKEEPER_<TOOL> overrides (see localtools): Java and tla2tools.jar through GATEKEEPER_JAVA and
GATEKEEPER_TLA2TOOLS, Semgrep from PATH or GATEKEEPER_SEMGREP.
"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import pr
from localtools import FOUND, cache_fakes, overrides, pin_then_tamper
from test_build import edit, git

from gatekeeper_tools import build, procs, registry
from gatekeeper_tools.config import load_workspace
from gatekeeper_tools.findings import Finding
from gatekeeper_tools.model import RunState

RUN = "acme-api1-r1"
FASTAPI_APP = Path(__file__).parent / "fixtures" / "fastapi_app" / "main.py"


JAVA, JAR, SEMGREP = FOUND.get("java"), FOUND.get("tla2tools"), FOUND.get("semgrep")
needs_tlc = pytest.mark.skipif(not (JAVA and JAR), reason="needs a working java and tla2tools.jar (PATH, GATEKEEPER_JAVA, GATEKEEPER_TLA2TOOLS)")
needs_semgrep = pytest.mark.skipif(not SEMGREP, reason="needs semgrep on PATH or GATEKEEPER_SEMGREP")


def wrapper(python: str) -> str:
	return f'#!/bin/sh\nexec "{python}" "$@"\n'


def remote(env, base: dict[str, str], head: dict[str, str]) -> dict:
	"""acme/api as a local repo: base on base-branch, head as PR 1. Files under .venv/bin are executable."""
	root = env.root / "remotes" / "acme/api"
	root.mkdir(parents=True)
	git("init", "-q", "-b", "main", cwd=root)
	git("config", "user.email", "t@t", cwd=root)
	git("config", "user.name", "t", cwd=root)

	def commit(files: dict[str, str], message: str) -> str:
		for rel, text in files.items():
			path = root / rel
			path.parent.mkdir(parents=True, exist_ok=True)
			path.write_text(text)
			if "/bin/" in rel:
				path.chmod(0o755)
		git("add", "-A", cwd=root)
		git("commit", "-q", "-m", message, cwd=root)
		return git("rev-parse", "HEAD", cwd=root)

	base_sha = commit(base, "base")
	git("branch", "-f", "base-branch", base_sha, cwd=root)
	head_sha = commit(head, "head")
	git("update-ref", "refs/pull/1/head", head_sha, cwd=root)
	return {"head_sha": head_sha, "base_sha": base_sha, "head_ref": "feature", "base_ref": "base-branch", "author": "dev"}


def bare(app):
	app.pop("db")
	app.pop("services")


async def checked_out(env, monkeypatch, base, head, change=bare):
	"""A run on PR 1 at built, with its head worktree made but nothing started."""
	env.vars["GATEKEEPER_GIT_REMOTE"] = str(env.root / "remotes" / "{slug}")
	env.vars |= overrides()
	for key, value in env.vars.items():
		monkeypatch.setenv(key, value)
	env.github["prs"]["acme/api#1"] = remote(env, base, head)
	edit(env, "api", change)
	assert (await env.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}]}))["ok"]
	build.prepare(registry.get(RUN), load_workspace("acme"), "head")
	for state in (RunState.prepped, RunState.built):
		registry.advance(RUN, state)
	return registry.get(RUN)


async def to_helpers_and_record(env, candidate) -> str:
	for state in (RunState.healthy, RunState.helpers):
		if registry.get(RUN).state != RunState.helpers:
			registry.advance(RUN, state)
	out = await env.call("record_finding", {"run": RUN, "finding": candidate})
	assert out["ok"], out
	return out["data"]["outcome"]


# TLC

SPEC = """---- MODULE Counter ----
EXTENDS Naturals
CONSTANTS Limit, Guard
VARIABLES n
Init == n = 0
Next == \\/ (Guard => n < Limit) /\\ n' = n + 1
        \\/ UNCHANGED n
AtMostLimit == n <= Limit
====
"""
BIG = """---- MODULE Big ----
EXTENDS Naturals
VARIABLES x, y
Init == x = 0 /\\ y = 0
Next == \\/ x < 3000 /\\ x' = x + 1 /\\ UNCHANGED y
        \\/ y < 3000 /\\ y' = y + 1 /\\ UNCHANGED x
====
"""


def cfg(guard: str) -> str:
	return f"CONSTANTS Limit = 3\n Guard = {guard}\nINIT Init\nNEXT Next\nINVARIANT AtMostLimit\n"


@pytest.fixture
async def tla_run(env, monkeypatch):
	env.vars |= overrides()
	for key, value in env.vars.items():
		monkeypatch.setenv(key, value)
	env.github["prs"]["acme/api#1"] = pr("a")
	assert (await env.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}]}))["ok"]
	for state in (RunState.prepped, RunState.built):
		registry.advance(RUN, state)
	folder = registry.get(RUN).folder / "proofs" / "architecture"
	folder.mkdir(parents=True)
	for name, text in {"Counter.tla": SPEC, "ok.cfg": cfg("TRUE"), "off.cfg": cfg("FALSE"), "Big.tla": BIG, "big.cfg": "INIT Init\nNEXT Next\n"}.items():
		(folder / name).write_text(text)
	return env


def tlc(env, **args):
	return env.call("run_tlc", {"run": RUN, "heap_mb": 256, "timeout": 120, **args})


@needs_tlc
async def test_tlc_pass_needs_a_failing_negative_run(tla_run):
	checked = await tlc(tla_run, spec="proofs/architecture/Counter.tla", cfg="proofs/architecture/ok.cfg", negative_cfg="proofs/architecture/off.cfg")
	assert checked["ok"], checked
	assert checked["data"]["status"] == "no_error" and checked["data"]["negative"] == "violation"
	assert checked["data"]["label"].startswith("no error found") and checked["data"]["candidates"] == []
	lone = await tlc(tla_run, spec="proofs/architecture/Counter.tla", cfg="proofs/architecture/ok.cfg")
	assert lone["data"]["label"].startswith("unchecked model")
	vacuous = await tlc(tla_run, spec="proofs/architecture/Counter.tla", cfg="proofs/architecture/ok.cfg", negative_cfg="proofs/architecture/ok.cfg")
	assert vacuous["data"]["label"].startswith("vacuous")
	assert not list((registry.get(RUN).folder / "tla").glob("*/states"))


@needs_tlc
async def test_tlc_counterexample_is_a_tla_candidate_that_keeps_its_id(tla_run):
	first = await tlc(tla_run, spec="proofs/architecture/Counter.tla", cfg="proofs/architecture/off.cfg")
	assert first["ok"] and first["data"]["status"] == "violation", first
	(candidate,) = first["data"]["candidates"]
	Finding.model_validate(candidate)
	assert candidate["id"] == "TLA-1" and candidate["location"]["line"] == 8 and "AtMostLimit" in candidate["title"]
	assert "State 5" in candidate["trigger"] and candidate["verification"] == "read"
	again = await tlc(tla_run, spec="proofs/architecture/Counter.tla", cfg="proofs/architecture/off.cfg")
	assert again["data"]["candidates"][0]["id"] == "TLA-1"
	assert await to_helpers_and_record(tla_run, candidate) == "candidate"


@needs_tlc
async def test_tlc_past_the_disk_cap_is_killed_and_keeps_its_output(tla_run):
	out = await tlc(tla_run, spec="proofs/architecture/Big.tla", cfg="proofs/architecture/big.cfg", disk_cap_mb=1, heap_mb=64)
	assert out["refusal"]["code"] == "disk_cap", out
	(folder,) = (registry.get(RUN).folder / "tla").iterdir()
	assert (folder / "tlc.out").stat().st_size > 0 and not (folder / "states").exists()


async def test_tlc_refuses_files_outside_proofs_and_a_missing_jar(tla_run, monkeypatch):
	outside = registry.get(RUN).folder / "Spec.tla"
	outside.write_text(SPEC)
	out = await tlc(tla_run, spec=str(outside), cfg="proofs/architecture/ok.cfg")
	assert out["refusal"]["code"] == "bad_input", out
	java = tla_run.root / "java"
	java.write_text("#!/bin/sh\n")
	tla_run.vars |= {"GATEKEEPER_JAVA": str(java), "GATEKEEPER_TLA2TOOLS": str(tla_run.root / "missing.jar")}
	missing = await tlc(tla_run, spec="proofs/architecture/Counter.tla", cfg="proofs/architecture/ok.cfg")
	assert missing["refusal"]["code"] == "tool_missing" and "GATEKEEPER_TLA2TOOLS" in missing["summary"], missing


async def test_tlc_and_semgrep_take_their_tools_from_the_cache_and_refuse_a_tampered_one(tla_run, monkeypatch):
	cached = cache_fakes(tla_run, monkeypatch, ["java", "tla2tools"])
	cached["java"].write_text("#!/bin/sh\necho swapped\n")
	out = await tlc(tla_run, spec="proofs/architecture/Counter.tla", cfg="proofs/architecture/ok.cfg")
	assert out["refusal"]["code"] == "checksum_failed" and "java" in out["summary"] and "install java" in out["summary"], out
	pin_then_tamper(tla_run, monkeypatch, "semgrep")
	out = await tla_run.call("run_semgrep", {"run": RUN, "repo": "acme/api"})
	assert out["refusal"]["code"] == "checksum_failed" and "GATEKEEPER_SEMGREP" in out["summary"], out


# Semgrep

SG_BASE = {"a.py": "import yaml\n\n\ndef load(x):\n    return yaml.load(x)\n"}
SG_HEAD = {
	"a.py": "import yaml\n\n\ndef load(x):\n    return yaml.load(x)\n\n\ndef twice(x):\n    return [load(x), load(x)]\n",
	"b.py": "import subprocess\n\n\ndef run(cmd):\n    print(cmd)\n    return subprocess.run(cmd, shell=True)\n",
	"web/page.rb": "PAGE = 1\n",
}
HOUSE_RULE = "rules:\n  - id: no-print\n    languages: [python]\n    severity: INFO\n    message: use the logger\n    metadata: {category: style}\n    pattern: print(...)\n"


@needs_semgrep
async def test_semgrep_reports_only_hits_new_against_base(env, monkeypatch):
	pack = env.root / "clones" / "api" / ".gatekeeper" / "profile" / "semgrep"
	pack.mkdir(parents=True)
	(pack / "house.yml").write_text(HOUSE_RULE)
	await checked_out(env, monkeypatch, SG_BASE, SG_HEAD)
	out = await env.call("run_semgrep", {"run": RUN, "repo": "acme/api"})
	assert out["ok"], out
	data = out["data"]
	assert sorted(data["layers"]) == ["adapter django_drf", "generic", "workspace"] and data["skipped"] == ["web/page.rb"]
	assert data["head_hits"] == 3 and data["base_hits"] == 1 and data["new_hits"] == 2
	by_rule = {c["check"][0]: c for c in data["candidates"]}
	assert set(by_rule) == {"SG-RULE-shell-command", "SG-RULE-no-print"}
	shell = by_rule["SG-RULE-shell-command"]
	assert shell["location"] == {"path": "b.py", "line": 6, "on_diff": True} and shell["owning_area"] == "security"
	assert by_rule["SG-RULE-no-print"]["owning_area"] == "code"
	again = await env.call("run_semgrep", {"run": RUN, "repo": "acme/api"})
	assert {c["id"] for c in again["data"]["candidates"]} == {c["id"] for c in data["candidates"]}
	assert await to_helpers_and_record(env, shell) == "candidate"

	edit(env, "api", lambda app: app.update(dir="web"))
	none = await env.call("run_semgrep", {"run": RUN, "repo": "acme/api"})
	assert none["refusal"]["code"] == "no_rules" and "web/page.rb" in none["summary"], none


# Hypothesis

COUNTER = """import os


def spend(balance, charges):
    for charge in charges:
        balance = balance - charge if os.environ.get("TOY_IMPL") == "buggy" else max(balance - charge, 0)
    return balance
"""
PROPERTY = """from hypothesis import given, strategies as st

import counter


@given(st.integers(0, 100), st.lists(st.integers(0, 50)))
def test_balance_never_negative(balance, charges):
    assert counter.spend(balance, charges) >= 0
"""


def venv(root: Path, *packages: str) -> Path:
	"""A venv built from uv's cache only; the test never downloads."""
	uv = shutil.which("uv")
	if not uv:
		pytest.skip("needs uv to build the app's venv")
	subprocess.run([uv, "venv", "-q", str(root)], check=True, capture_output=True)
	python = root / "bin" / "python"
	if packages and subprocess.run([uv, "pip", "install", "-q", "--offline", "--python", str(python), *packages], check=False, capture_output=True).returncode:
		pytest.skip(f"{', '.join(packages)} are not in uv's cache, and the test does not download them")
	return python


async def hypothesis_run(env, monkeypatch, python: Path):
	files = {"counter.py": COUNTER, ".venv/bin/python": wrapper(str(python))}
	run = await checked_out(env, monkeypatch, {"counter.py": "def spend(balance, charges):\n    return balance\n"}, files)
	proofs = run.folder / "proofs" / "stress"
	proofs.mkdir(parents=True)
	(proofs / "test_claim.py").write_text(PROPERTY)
	return run


async def test_hypothesis_holds_and_falsifies_in_the_apps_own_venv(env, monkeypatch):
	await hypothesis_run(env, monkeypatch, venv(env.root / "appvenv", "hypothesis", "pytest"))
	held = await env.call("run_hypothesis", {"run": RUN, "test": "proofs/stress/test_claim.py"})
	assert held["ok"] and held["data"]["status"] == "held" and held["data"]["candidates"] == [], held
	bad = await env.call("run_hypothesis", {"run": RUN, "test": "proofs/stress/test_claim.py", "env": {"TOY_IMPL": "buggy"}})
	assert bad["ok"] and bad["data"]["status"] == "falsified", bad
	(candidate,) = bad["data"]["candidates"]
	assert candidate["id"] == "HYP-1" and "charges=[1]" in candidate["trigger"] and candidate["verification"] == "tested"
	assert await to_helpers_and_record(env, candidate) == "graded"


async def test_hypothesis_refuses_a_venv_without_it_a_test_outside_proofs_and_db_without_one(env, monkeypatch):
	run = await hypothesis_run(env, monkeypatch, venv(env.root / "barevenv"))
	out = await env.call("run_hypothesis", {"run": RUN, "test": "proofs/stress/test_claim.py"})
	assert out["refusal"]["code"] == "tool_missing" and "uv add --dev hypothesis pytest" in out["summary"], out
	(run.folder / "test_outside.py").write_text(PROPERTY)
	outside = await env.call("run_hypothesis", {"run": RUN, "test": "test_outside.py"})
	assert outside["refusal"]["code"] == "bad_input", outside
	no_db = await env.call("run_hypothesis", {"run": RUN, "test": "proofs/stress/test_claim.py", "db": True})
	assert no_db["refusal"]["code"] == "not_configured" and "no db" in no_db["summary"], no_db


# Gate check

SERVE = """import sys

import uvicorn
from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse

import main


def current_user(request: Request):
	user = request.cookies.get("sid")
	if not user:
		raise HTTPException(401)
	return user


def paid_plan(user=Depends(current_user)):
	if user.startswith("free-"):
		raise HTTPException(402, "plan required")
	return user


for dep, real in ((main.get_current_user, current_user), (main.require_paid_plan, paid_plan), (main.require_permission, current_user)):
	main.api.dependency_overrides[dep] = real


@main.app.post("/login")
async def login(request: Request):
	resp = JSONResponse({})
	resp.set_cookie("sid", (await request.json())["email"])
	return resp


uvicorn.run(main.app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
"""


def gated_app(app):
	bare(app)
	app["adapters"] = ["fastapi"]
	app["entry"] = "main:app"
	app["build"] = {"processes": {"web": {"cmd": ".venv/bin/python serve.py ${PORT}", "health_path": "/health"}}}
	app["auth"] = {"kind": "session_cookie", "login": {"path": "/login"}}
	app["gates"] = {
		"classes": {"auth": ["get_current_user"], "plan": ["require_paid_plan"], "perm": ["require_permission"]},
		"control": {"path": "/api/reports", "free_actor_status": 402},
	}
	app["actors"]["roles"]["free-owner"]["expect"] = {"control": 402, "plan": 402}


@pytest.fixture
async def gated(env, monkeypatch):
	"""The FastAPI fixture served for real: base without the planted route, head with it."""
	head_main = FASTAPI_APP.read_text()
	planted = head_main.index('@api.post("/reports/export")')
	base_main = head_main[:planted] + head_main[head_main.index('@api.delete("/members'):]
	common = {"serve.py": SERVE, ".venv/bin/python": wrapper(sys.executable)}
	env.vars["GATEKEEPER_GIT_REMOTE"] = str(env.root / "remotes" / "{slug}")
	for key, value in env.vars.items():
		monkeypatch.setenv(key, value)
	env.github["prs"]["acme/api#1"] = remote(env, {"main.py": base_main, **common}, {"main.py": head_main, **common})
	edit(env, "api", gated_app)
	assert (await env.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}]}))["ok"]
	up = await env.call("build_up", {"run": RUN})
	assert up["ok"], up
	yield env
	for row in registry.procs(RUN):
		procs.stop(row, [], grace=2)


async def test_gate_check_finds_the_planted_ungated_paid_route(gated):
	static = await gated.call("gate_check", {"run": RUN})
	assert static["ok"], static
	assert static["data"]["base_routes"] == "listed by the adapter" and static["data"]["changed"] == 1
	assert static["data"]["weaker"] == ["POST /api/reports/export lacks plan"]
	(read,) = static["data"]["candidates"]
	assert read["id"] == "GATE-1" and read["verification"] == "read" and read["location"]["on_diff"] and read["location"]["path"] == "main.py"

	live = await gated.call("gate_check", {"run": RUN, "target": "api"})
	assert live["ok"], live
	matrix = live["data"]["matrix"]
	assert matrix["control"] == {"request": "GET /api/reports", "status": 402}
	assert matrix["classes"]["plan"] == {"expected": 402, "routes": 1, "refused": 1}
	(proved,) = live["data"]["candidates"]
	assert proved["id"] == "GATE-1" and proved["verification"] == "verified_on_build" and "answered 200" in proved["failure"]
	assert await to_helpers_and_record(gated, proved) == "graded"


async def test_gate_check_refuses_when_the_control_is_not_refused_or_no_adapter_lists_routes(gated):
	edit(gated, "api", lambda app: app["gates"]["control"].update(path="/health"))
	off = await gated.call("gate_check", {"run": RUN, "target": "api"})
	assert off["refusal"]["code"] == "gate_off" and "inconclusive" in off["summary"], off
	edit(gated, "api", lambda app: app.update(adapters=[]))
	none = await gated.call("gate_check", {"run": RUN})
	assert none["refusal"]["code"] == "unsupported" and "openapi_only or manual" in none["summary"], none
