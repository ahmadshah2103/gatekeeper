"""django_drf, openapi_only, manual and nextjs: each on its own fixture app, with the same planted ungated paid route."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from gatekeeper_tools.adapters import base, contract
from gatekeeper_tools.adapters.base import AppCheckout, Cap, UxRoute
from gatekeeper_tools.model import Refused

FIXTURES = Path(__file__).parent / "fixtures"
ENV = {"PATH": os.environ["PATH"]}

# adapter: fixture dir, entry, config classes, and the (method, path) of the paid, planted, member and open routes
CASES = {
	"django_drf": (
		"django_app",
		"shop.settings",
		{"auth": ["IsAuthenticated"], "plan": ["HasActivePlan"], "perm": ["HasOrgPermission"]},
		[("GET", "/api/reports/"), ("POST", "/api/reports/export/"), ("DELETE", "/api/members/{member_id}/"), ("GET", "/health/")],
	),
	"openapi_only": (
		"openapi_app",
		"openapi.yaml",
		{"auth": ["session"], "plan": ["paid_plan"], "perm": ["members:write"]},
		[("GET", "/api/reports"), ("POST", "/api/reports/export"), ("DELETE", "/api/members/{member_id}"), ("GET", "/health")],
	),
	"manual": (
		"manual_app",
		"routes.yml",
		{"auth": ["session"], "plan": ["paid_plan"], "perm": ["org_permission"]},
		[("GET", "/api/reports"), ("POST", "/api/reports/export"), ("DELETE", "/api/members/{member_id}"), ("GET", "/health")],
	),
	"nextjs": (
		"nextjs_app",
		None,
		{"auth": ["auth"], "plan": ["requirePaidPlan"], "perm": ["withPermission"]},
		[("GET", "/api/reports"), ("POST", "/api/reports/export"), ("DELETE", "/api/members/{memberId}"), ("HEAD", "/api/members/{memberId}")],
	),
}


def app_copy(tmp_path: Path, adapter_id: str, entry: str | None = "") -> AppCheckout:
	"""A copy of the adapter's fixture whose .venv python is the test interpreter, which has django and DRF."""
	fixture, default_entry, _, _ = CASES[adapter_id]
	root = tmp_path / fixture
	shutil.copytree(FIXTURES / fixture, root)
	(root / ".venv" / "bin").mkdir(parents=True)
	python = root / ".venv" / "bin" / "python"
	python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
	python.chmod(0o755)
	return AppCheckout(dir=root, entry=default_entry if entry == "" else entry, env=ENV)


def git_checkout(app: AppCheckout) -> Path:
	subprocess.run(["git", "init", "-q", str(app.dir)], check=True)
	return app.dir


def refusal(fn) -> tuple[str, str]:
	with pytest.raises(Refused) as e:
		fn()
	return e.value.refusal.code, e.value.refusal.reason


@pytest.mark.parametrize("adapter_id", CASES)
def test_adapter_passes_the_contract_on_its_fixture(tmp_path, adapter_id):
	assert contract.check(base.get(adapter_id), app_copy(tmp_path, adapter_id)) == []


@pytest.mark.parametrize("adapter_id", CASES)
def test_planted_paid_route_shows_without_its_plan_gate(tmp_path, adapter_id):
	_, _, classes, (paid, planted, member, open_) = CASES[adapter_id]
	adapter = base.get(adapter_id)
	app = app_copy(tmp_path, adapter_id)
	gates = {(r.method, r.path): r.gates for r in base.classify(adapter.routes(app), classes)}
	assert (gates[paid], gates[planted], gates[member], gates[open_]) == (["auth", "plan"], ["auth"], ["auth", "perm"], [])
	if adapter_id != "manual":
		by_default = {(r.method, r.path): r.gates for r in base.classify(adapter.routes(app), adapter.default_gate_classes())}
		assert "plan" in by_default[paid] and "plan" not in by_default[planted] and "auth" in by_default[planted]


def test_django_route_points_at_the_action_that_serves_it(tmp_path):
	app = app_copy(tmp_path, "django_drf")
	route = next(r for r in base.get("django_drf").routes(app) if r.path == "/api/reports/export/")
	assert route.name == "ReportViewSet.export" and route.file == "shop/views.py"
	assert "def export" in (app.dir / route.file).read_text().splitlines()[route.line]


def test_openapi_route_points_at_its_operation(tmp_path):
	app = app_copy(tmp_path, "openapi_only")
	route = next(r for r in base.get("openapi_only").routes(app) if r.name == "exportReports")
	lines = (app.dir / "openapi.yaml").read_text().splitlines()
	assert lines[route.line - 1].strip() == "post:" and "Planted" in lines[route.end_line - 1]


def test_ux_routes_from_the_app_router_and_a_manual_file(tmp_path):
	pages = base.get("nextjs").ux_routes(app_copy(tmp_path, "nextjs"))
	assert [p.path for p in pages] == ["/", "/docs/{slug}", "/pricing", "/projects/{projectId}"]
	assert pages[3].params == ["projectId"] and pages[3].file == "app/projects/[projectId]/page.tsx"
	manual = base.get("manual").ux_routes(app_copy(tmp_path / "m", "manual"))
	assert [(u.path, u.params, u.file) for u in manual] == [("/", [], "routes.yml"), ("/projects/{project_id}", ["project_id"], "handlers.py")]


def test_contract_names_what_a_broken_ux_adapter_gets_wrong(tmp_path):
	class Broken:
		id = "broken"
		capabilities = frozenset({Cap.ux_routes})

		def default_gate_classes(self):
			return {}

		def ux_routes(self, app):
			return [UxRoute(path="projects/[id]", file="nope.tsx"), UxRoute(path="/a/{id}/{id}", file="?"), UxRoute(path="/a/{id}/{id}", file="?")]

	problems = contract.check(Broken(), AppCheckout(dir=tmp_path, env={}))
	for expected in ("start with /", "framework parameter syntax", "nope.tsx does not exist", "repeats", "listed twice"):
		assert any(expected in p for p in problems), (expected, problems)


def test_django_refusals(tmp_path):
	adapter = base.get("django_drf")
	assert refusal(lambda: adapter.routes(app_copy(tmp_path / "a", "django_drf", entry=None)))[0] == "not_configured"
	app = app_copy(tmp_path / "b", "django_drf")
	(app.dir / "shop" / "urls.py").write_text("raise RuntimeError('urlconf broken')\n")
	code, reason = refusal(lambda: adapter.routes(app))
	assert code == "adapter_failed" and "urlconf broken" in reason


def test_openapi_refusals(tmp_path):
	adapter = base.get("openapi_only")
	assert refusal(lambda: adapter.routes(app_copy(tmp_path / "a", "openapi_only", entry=None)))[0] == "not_configured"
	assert refusal(lambda: adapter.routes(app_copy(tmp_path / "b", "openapi_only", entry="../manual_app/routes.yml")))[0] == "bad_config"
	assert refusal(lambda: adapter.routes(app_copy(tmp_path / "c", "openapi_only", entry="missing.yaml")))[0] == "not_found"
	app = app_copy(tmp_path / "d", "openapi_only")
	(app.dir / "openapi.yaml").write_text("title: not a spec\n")
	assert refusal(lambda: adapter.routes(app))[0] == "bad_input"
	(app.dir / "openapi.yaml").write_text(yaml.safe_dump({"openapi": "3.1.0", "paths": {"/x": {"$ref": "other.yaml#/x"}}}))
	code, reason = refusal(lambda: adapter.routes(app))
	assert code == "unsupported" and "/x" in reason


def test_manual_refuses_a_malformed_routes_file_by_entry(tmp_path):
	app = app_copy(tmp_path, "manual")
	(app.dir / "routes.yml").write_text(yaml.safe_dump({"routes": [{"method": "get", "path": "/a"}], "ux_routes": [{"path": "/p/[id]"}]}))
	code, reason = refusal(lambda: base.get("manual").routes(app))
	assert code == "bad_config" and "routes.0.method" in reason and "ux_routes.0.path" in reason
	(app.dir / "routes.yml").write_text(yaml.safe_dump({"routes": [{"method": "GET", "path": "/a", "file": "../../etc/passwd", "line": 1}]}))
	assert "inside the app dir" in refusal(lambda: base.get("manual").routes(app))[1]


def test_nextjs_refuses_the_pages_router_and_a_missing_app_dir(tmp_path):
	(tmp_path / "pages").mkdir()
	code, reason = refusal(lambda: base.get("nextjs").ux_routes(AppCheckout(dir=tmp_path, env={})))
	assert code == "unsupported" and "manual" in reason
	assert refusal(lambda: base.get("nextjs").routes(AppCheckout(dir=tmp_path / "pages", env={})))[0] == "not_found"


async def test_list_routes_reads_a_django_app_through_its_config(env):
	path = env.config_path("api")
	data = yaml.safe_load(path.read_text())
	data["apps"]["backend"]["entry"] = "shop.settings"
	path.write_text(yaml.safe_dump(data))
	root = git_checkout(app_copy(env.root, "django_drf"))
	out = await env.call("list_routes", {"workspace": "acme", "repo": "acme/api", "app": "backend", "checkout": str(root)})
	assert out["ok"], out
	listed = {(r["method"], r["path"]): r["gates"] for r in json.loads(Path(out["artifacts"][0]["path"]).read_text())}
	assert out["data"]["adapter"] == "django_drf" and "plan" not in listed[("POST", "/api/reports/export/")]
