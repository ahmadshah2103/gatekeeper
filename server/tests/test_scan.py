"""Setup scanners on the fixture repos: each value with its evidence and status, and an ask wherever nothing backs one."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from gatekeeper_tools import scan
from gatekeeper_tools.github import FixtureGitHub
from gatekeeper_tools.scan.facts import Evidence, Fact, ScanResult, Status

FIXTURES = Path(__file__).parent / "fixtures"
FOUND, INFERRED, ASK = Status.found, Status.inferred, Status.ask

# fixture: field -> (status, value). An ask's value is None.
EXPECTED = {
	"fastapi_app": {
		"apps": (INFERRED, {"backend": {"role": "backend", "dir": "."}}),
		"apps.backend.languages": (FOUND, [{"name": "python", "version": ">=3.12"}]),
		"apps.backend.adapters": (INFERRED, ["fastapi"]),
		"apps.backend.entry": (INFERRED, "main:app"),
		"apps.backend.build.install": (FOUND, "uv sync --frozen"),
		"apps.backend.build.processes": (INFERRED, {"web": {"cmd": "uv run uvicorn main:app --host 127.0.0.1 --port ${PORT}"}}),
		"apps.backend.build.processes.web.health_path": (INFERRED, "/health"),
		"apps.backend.build.env_files": (FOUND, [".env.example"]),
		"apps.backend.services": (FOUND, [{"name": "postgres", "image": "pgvector/pgvector:pg16"}, {"name": "redis", "image": "redis:7"}]),
		"apps.backend.db.engine": (FOUND, "postgres"),
		"apps.backend.db.service": (FOUND, "postgres"),
		"apps.backend.db.extensions": (FOUND, ["pg_trgm", "vector"]),
		"apps.backend.db.migrate": (FOUND, "uv run alembic upgrade head"),
		"apps.backend.db.seed": (ASK, None),
		"apps.backend.auth.kind": (INFERRED, "bearer"),
		"apps.backend.auth.login.path": (INFERRED, "/auth/token"),
		"apps.backend.auth.login.body": (INFERRED, "form"),
		"apps.backend.auth.login.user_field": (INFERRED, "username"),
		"apps.backend.auth.token_from": (INFERRED, "json:access_token"),
		"apps.backend.actors.roles": (INFERRED, ["owner", "admin", "member"]),
		"apps.backend.actors.free_actor": (ASK, None),
		"apps.backend.actors.other_tenant": (ASK, None),
		"apps.backend.gates.classes": (INFERRED, {"auth": ["get_current_user"], "perm": ["require_permission"], "plan": ["require_paid_plan"]}),
		"apps.backend.gates.control": (ASK, None),
		"apps.backend.scratch.env_set": (ASK, None),
		"ci.trust_checks": (INFERRED, ["test (3.12)", "test (3.13)"]),
		"ci.ignore": (INFERRED, ["deploy-preview"]),
		"sensitive.tier1": (INFERRED, [".github/workflows/**", "auth.py", "migrations/**"]),
		"tools.gate_check": (INFERRED, "on_trigger"),
		"tools.schemathesis": (INFERRED, "on_trigger"),
		"tools.ux_grid": (INFERRED, "off"),
		"tools.tla": (ASK, None),
	},
	"django_app": {
		"apps.backend.adapters": (INFERRED, ["django_drf"]),
		"apps.backend.entry": (FOUND, "shop.settings"),
		"apps.backend.build.install": (INFERRED, "pip install -r requirements.txt"),
		"apps.backend.build.processes": (INFERRED, {"web": {"cmd": "python manage.py runserver 127.0.0.1:${PORT}"}}),
		"apps.backend.services": (FOUND, [{"name": "db", "image": "postgis/postgis:16-3.4"}, {"name": "cache", "image": "redis:7-alpine"}]),
		"apps.backend.db.service": (FOUND, "db"),
		"apps.backend.db.extensions": (FOUND, ["pg_trgm"]),
		"apps.backend.db.migrate": (INFERRED, "python manage.py migrate"),
		"apps.backend.auth.kind": (INFERRED, "session_cookie"),
		"apps.backend.auth.login.path": (ASK, None),
		"apps.backend.actors.roles": (INFERRED, ["owner", "billing", "viewer"]),
		"apps.backend.gates.classes": (INFERRED, {"auth": ["IsAuthenticated"], "perm": ["HasOrgPermission"], "plan": ["HasActivePlan"]}),
		"ci.trust_checks": (ASK, None),
		"tools.ux_grid": (INFERRED, "off"),
	},
	"nextjs_app": {
		"apps": (INFERRED, {"frontend": {"role": "frontend", "dir": "."}}),
		"apps.frontend.frameworks": (FOUND, [{"name": "next", "spec": "next 15.1.0"}]),
		"apps.frontend.adapters": (INFERRED, ["nextjs"]),
		"apps.frontend.build.install": (INFERRED, "pnpm install --frozen-lockfile"),
		"apps.frontend.build.build": (INFERRED, "pnpm build"),
		"apps.frontend.build.processes": (INFERRED, {"web": {"cmd": "pnpm start"}}),
		"apps.frontend.auth.kind": (INFERRED, "session_cookie"),
		"apps.frontend.gates.classes": (INFERRED, {"auth": ["auth"], "perm": ["withPermission"], "plan": ["requirePaidPlan"]}),
		"apps.frontend.ux.tokens": (INFERRED, ["app/globals.css", "tailwind.config.ts"]),
		"apps.frontend.ux.component_library": (FOUND, ["shadcn/ui"]),
		"apps.frontend.ux.design_system": (ASK, None),
		"apps.frontend.ux.dark_mode": (INFERRED, True),
		"apps.frontend.ux.reference_apps": (ASK, None),
		"apps.frontend.ux.viewports": (ASK, None),
		"tools.ux_grid": (INFERRED, "always"),
		"tools.gate_check": (INFERRED, "on_trigger"),
	},
	"openapi_app": {
		"apps": (INFERRED, {"backend": {"role": "backend", "dir": "."}}),
		"apps.backend.adapters": (INFERRED, ["openapi_only"]),
		"apps.backend.entry": (INFERRED, "openapi.yaml"),
		"apps.backend.build.install": (ASK, None),
		"apps.backend.auth.kind": (ASK, None),
		"apps.backend.gates.classes": (INFERRED, {"auth": ["oauth", "session"], "perm": ["members:write"], "plan": ["paid_plan"]}),
		"apps.backend.db.engine": (ASK, None),
		"tools.schemathesis": (INFERRED, "on_trigger"),
	},
	"manual_app": {
		"apps": (ASK, None),
		"base_branch.default": (ASK, None),
		"ci.trust_checks": (ASK, None),
		"tools": (ASK, None),
	},
	"library_app": {
		"apps": (INFERRED, {"library": {"role": "library", "dir": "."}}),
		"apps.library.languages": (FOUND, [{"name": "python", "version": ">=3.12"}]),
		"apps.library.build.install": (FOUND, "uv sync --frozen"),
		"ci.trust_checks": (INFERRED, ["test"]),
		"tools.gate_check": (INFERRED, "off"),
		"tools.schemathesis": (INFERRED, "off"),
		"tools.ux_grid": (INFERRED, "off"),
	},
}


def run(root: Path, slug: str = "acme/api", gh=None) -> ScanResult:
	result = scan.scan(root, slug, gh)
	assert result.errors == []
	return result


@pytest.mark.parametrize("fixture", sorted(EXPECTED))
def test_scanners_give_the_expected_values(fixture):
	result = run(FIXTURES / fixture)
	for field, (status, value) in EXPECTED[fixture].items():
		fact = result.get(field)
		assert fact is not None, f"{fixture}: no fact for {field}"
		assert (fact.status, fact.value) == (status, value), f"{fixture}: {field}"


@pytest.mark.parametrize("fixture", sorted(EXPECTED))
def test_every_value_points_at_a_real_line(fixture):
	"""A found or inferred value carries evidence, and each file and line it names exists in the checkout."""
	root = FIXTURES / fixture
	for fact in run(root).facts:
		if fact.status is ASK:
			continue
		assert fact.evidence, fact.field
		for ev in fact.evidence:
			lines = (root / ev.file).read_text().splitlines()
			assert 1 <= ev.line <= max(len(lines), 1), (fact.field, ev)


def test_evidence_quotes_the_line_it_names():
	fact = run(FIXTURES / "fastapi_app").get("apps.backend.db.migrate")
	ev = fact.evidence[0]
	assert (ev.file, ev.line) == (".github/workflows/ci.yml", 18)
	assert ev.text == "uv run alembic upgrade head"


def test_a_value_without_evidence_cannot_be_confident():
	with pytest.raises(ValidationError):
		Fact(scanner="x", field="f", status=FOUND, value="main")
	with pytest.raises(ValidationError):
		Fact(scanner="x", field="f", status=ASK, value="main", question="which?")
	with pytest.raises(ValidationError):
		Evidence(text="no file, no line, no API")


def test_two_ci_installs_become_an_ask_listing_both(tmp_path):
	root = tmp_path / "repo"
	shutil.copytree(FIXTURES / "fastapi_app", root)
	ci = root / ".github/workflows/ci.yml"
	ci.write_text(ci.read_text().replace("      - run: uvx ruff check .", "      - run: uv sync --frozen --group lint"))
	fact = run(root).get("apps.backend.build.install")
	assert fact.status is ASK
	assert fact.candidates == ["uv sync --frozen", "uv sync --frozen --group lint"]
	assert len(fact.evidence) == 2


def test_monorepo_names_each_app_and_reads_its_ci_steps(tmp_path):
	root = tmp_path / "mono"
	shutil.copytree(FIXTURES / "fastapi_app", root / "api", ignore=shutil.ignore_patterns(".github"))
	shutil.copytree(FIXTURES / "nextjs_app", root / "web")
	(root / ".github/workflows").mkdir(parents=True)
	(root / ".github/workflows/ci.yml").write_text(
		"jobs:\n"
		"  api:\n    defaults:\n      run:\n        working-directory: api\n    steps:\n      - run: uv sync --frozen --group test\n      - run: uv run pytest\n"
		"  web:\n    steps:\n      - run: cd web && pnpm install --frozen-lockfile\n      - run: cd web && pnpm build\n"
	)
	result = run(root, "acme/mono")
	assert result.get("apps").value == {"backend": {"role": "backend", "dir": "api"}, "frontend": {"role": "frontend", "dir": "web"}}
	assert result.get("apps.backend.build.install").value == "uv sync --frozen --group test"
	assert result.get("apps.backend.build.env_files").value == ["api/.env.example"]  # build.env_files is repo-relative
	assert result.get("apps.frontend.ux.tokens").value == ["app/globals.css", "tailwind.config.ts"]  # the app's own files
	assert result.get("apps.frontend.build.install").status is FOUND
	assert result.get("apps.frontend.build.install").value == "pnpm install --frozen-lockfile"
	assert result.get("apps.frontend.build.build").value == "pnpm build"
	assert result.get("ci.trust_checks").value == ["api"]


def test_pairing_reads_a_link_to_a_repo_of_the_same_owner(tmp_path):
	root = tmp_path / "repo"
	shutil.copytree(FIXTURES / "fastapi_app", root)
	(root / "README.md").write_text("The UI lives in https://github.com/acme/web and docs in https://github.com/other/docs.\n")
	fact = run(root).get("pairs_with")
	assert (fact.status, fact.value) == (INFERRED, [{"repo": "acme/web"}])
	assert (fact.evidence[0].file, fact.evidence[0].line) == ("README.md", 1)


def github(tmp_path, data: dict) -> FixtureGitHub:
	path = tmp_path / "github.json"
	path.write_text(json.dumps(data))
	return FixtureGitHub(str(path))


def test_branch_rules_and_check_names_come_from_the_api(tmp_path):
	gh = github(
		tmp_path,
		{
			"default_branches": {"acme/api": "develop"},
			"branch_rules": {
				"acme/api:develop": [
					{"type": "pull_request", "parameters": {"required_approving_review_count": 1, "dismiss_stale_reviews_on_push": True}},
					{"type": "pull_request", "parameters": {"required_approving_review_count": 2}},
					{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "test (3.12)"}]}},
				]
			},
			"check_runs": {"acme/api@develop": [{"id": i, "name": n, "head_sha": "d" * 40, "status": "completed"} for i, n in enumerate(["lint", "test (3.12)"])]},
		},
	)
	result = run(FIXTURES / "fastapi_app", gh=gh)
	branch = result.get("base_branch.default")
	assert (branch.status, branch.value, branch.evidence[0].api) == (FOUND, "develop", "repos/acme/api")
	expected = {"required_reviews": 2, "dismiss_stale_reviews": True, "code_owner_review": False, "required_checks": ["test (3.12)"], "merge_queue": False}
	for name, value in expected.items():
		fact = result.get(f"branch_rules.{name}")
		assert (fact.status, fact.value) == (FOUND, value), name
		assert fact.evidence[0].api == "repos/acme/api/rules/branches/develop"
	assert result.get("ci.check_names").value == ["lint", "test (3.12)"]
	assert result.get("ci.trust_checks").value == ["test (3.12)"]  # test (3.13) never ran on the base branch


def test_a_package_with_no_web_framework_is_a_library_that_starts_nothing():
	result = run(FIXTURES / "library_app")
	assert [(e.file, e.line, e.text) for e in result.get("apps").evidence] == [("pyproject.toml", 7, "library in .: [project.scripts]")]
	assert not [f.field for f in result.facts if f.field.endswith((".processes", ".adapters", ".entry"))]


def test_no_check_runs_on_the_base_branch_infers_check_names_from_the_workflows(tmp_path):
	gh = github(tmp_path, {"default_branches": {"acme/api": "main"}, "check_runs": {"acme/api@main": []}})
	names = run(FIXTURES / "fastapi_app", gh=gh).get("ci.check_names")
	assert (names.status, names.value) == (INFERRED, ["deploy-preview", "lint", "test (3.12)", "test (3.13)"])
	assert names.evidence[-1].text.startswith("0 check runs")


def test_unread_branch_rules_are_asked_never_guessed(tmp_path):
	classic = github(tmp_path, {"default_branches": {"acme/api": "main"}, "branch_rules": {"acme/api:main": []}, "protected": {"acme/api:main": True}})
	facts = [f for f in run(FIXTURES / "fastapi_app", gh=classic).facts if f.field.startswith("branch_rules.")]
	assert facts and all(f.status is ASK for f in facts)
	unreadable = github(tmp_path, {"default_branches": {"acme/api": "main"}})
	facts = [f for f in run(FIXTURES / "fastapi_app", gh=unreadable).facts if f.field.startswith("branch_rules.")]
	assert facts and all(f.status is ASK and f.evidence[0].api for f in facts)
	open_branch = github(tmp_path, {"default_branches": {"acme/api": "main"}, "branch_rules": {"acme/api:main": []}, "protected": {"acme/api:main": False}})
	reviews = run(FIXTURES / "fastapi_app", gh=open_branch).get("branch_rules.required_reviews")
	assert (reviews.status, reviews.value) == (FOUND, 0)


def test_scanners_only_read(tmp_path):
	root = tmp_path / "repo"
	shutil.copytree(FIXTURES / "fastapi_app", root)
	before = {p: p.stat().st_mtime_ns for p in root.rglob("*")}
	run(root)
	assert {p: p.stat().st_mtime_ns for p in root.rglob("*")} == before


def git_checkout(tmp_path: Path) -> Path:
	root = tmp_path / "checkout"
	shutil.copytree(FIXTURES / "fastapi_app", root)
	subprocess.run(["git", "init", "-q", str(root)], check=True)
	return root


async def test_setup_scan_writes_the_full_result_and_returns_a_summary(env, tmp_path):
	out = await env.call("setup_scan", {"repo_path": str(git_checkout(tmp_path)), "slug": "acme/api"})
	assert out["ok"], out
	result = ScanResult.model_validate_json(Path(out["artifacts"][0]["path"]).read_text())
	assert result.repo == "acme/api"
	assert result.get("apps.backend.adapters").value == ["fastapi"]
	assert out["data"]["counts"] == {s: sum(f.status == s for f in result.facts) for s in out["data"]["counts"]}
	assert "apps.backend.gates.control" in out["data"]["ask"]
	assert out["data"]["apps"] == {"backend": {"role": "backend", "dir": "."}}


async def test_setup_scan_refuses_a_folder_that_is_not_a_checkout(env, tmp_path):
	out = await env.call("setup_scan", {"repo_path": str(tmp_path), "slug": "acme/api"})
	assert out["refusal"]["code"] == "bad_input"
