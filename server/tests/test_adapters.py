import json
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

FIXTURE = Path(__file__).parent / "fixtures" / "fastapi_app"


def checkout(env, with_venv=True) -> Path:
	"""A git checkout of the fixture app whose .venv python is the test interpreter, which has fastapi."""
	root = env.root / "checkout"
	shutil.copytree(FIXTURE, root)
	subprocess.run(["git", "init", "-q", str(root)], check=True)
	if with_venv:
		(root / ".venv" / "bin").mkdir(parents=True)
		python = root / ".venv" / "bin" / "python"
		python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
		python.chmod(0o755)
	return root


def use_fastapi(env, classes=True):
	path = env.config_path("api")
	data = yaml.safe_load(path.read_text())
	app = data["apps"]["backend"]
	app["adapters"] = ["fastapi"]
	app["entry"] = "main:app"
	if classes:
		app["gates"]["classes"] = {"auth": ["get_current_user"], "plan": ["require_paid_plan"], "perm": ["require_permission"]}
	else:
		app.pop("gates")
	path.write_text(yaml.safe_dump(data))


async def routes(env, root):
	out = await env.call("list_routes", {"workspace": "acme", "repo": "acme/api", "app": "backend", "checkout": str(root)})
	assert out["ok"], out
	listed = json.loads(Path(out["artifacts"][0]["path"]).read_text())
	return out, {(r["method"], r["path"]): r for r in listed}


async def test_routes_cross_mounts_and_routers_with_config_classes(env):
	use_fastapi(env)
	out, by_route = await routes(env, checkout(env))
	assert out["data"]["classes_from"] == "config"
	assert by_route[("GET", "/api/reports")]["gates"] == ["auth", "plan"]
	assert by_route[("DELETE", "/api/members/{member_id}")]["gates"] == ["auth", "perm"]
	assert by_route[("GET", "/health")]["gates"] == []


async def test_planted_paid_route_without_plan_gate_is_exposed(env):
	use_fastapi(env)
	_, by_route = await routes(env, checkout(env))
	planted = by_route[("POST", "/api/reports/export")]
	assert planted["gates"] == ["auth"]
	assert planted["file"] == "main.py" and planted["line"] > 0


async def test_adapter_defaults_apply_without_config_classes(env):
	use_fastapi(env, classes=False)
	out, by_route = await routes(env, checkout(env))
	assert out["data"]["classes_from"] == "adapter defaults"
	assert by_route[("GET", "/api/reports")]["gates"] == ["auth", "plan"]


async def test_broken_app_refuses_with_the_error_tail(env):
	use_fastapi(env)
	root = checkout(env)
	(root / "main.py").write_text("raise RuntimeError('settings missing')\n")
	out = await env.call("list_routes", {"workspace": "acme", "repo": "acme/api", "app": "backend", "checkout": str(root)})
	assert out["refusal"]["code"] == "adapter_failed" and "settings missing" in out["summary"]


async def test_app_without_a_routes_adapter_says_unsupported(env):
	path = env.config_path("api")
	data = yaml.safe_load(path.read_text())
	data["apps"]["backend"]["adapters"] = []
	path.write_text(yaml.safe_dump(data))
	out = await env.call("list_routes", {"workspace": "acme", "repo": "acme/api", "app": "backend", "checkout": str(checkout(env))})
	assert out["refusal"]["code"] == "unsupported" and "openapi_only or manual" in out["summary"]


def test_fastapi_passes_the_adapter_contract(env):
	from gatekeeper_tools.adapters import contract
	from gatekeeper_tools.adapters.base import AppCheckout
	from gatekeeper_tools.adapters.fastapi import FastApiAdapter

	root = checkout(env)
	assert contract.check(FastApiAdapter(), AppCheckout(dir=root, entry="main:app", env={"PATH": "/usr/bin:/bin"})) == []


def test_contract_names_what_a_broken_adapter_gets_wrong(env):
	from gatekeeper_tools.adapters import contract
	from gatekeeper_tools.adapters.base import AppCheckout, Cap, Route

	class Broken:
		id = "Broken"
		capabilities = frozenset({Cap.routes})
		calls = 0

		def default_gate_classes(self):
			return {"auth": []}

		def routes(self, app):
			self.calls += 1
			return [Route(method="get", path="items", name="x", file="/etc/passwd", line=self.calls, end_line=1, deps=[""])]

	problems = contract.check(Broken(), AppCheckout(dir=env.root, env={}))
	for expected in ("not lower-case", "gate class 'auth'", "upper-case HTTP", "start with /", "empty dependency", "inside the checkout", "second call"):
		assert any(expected in p for p in problems), (expected, problems)
