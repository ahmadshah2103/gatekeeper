"""triggers, ci_trust and run_tests: trigger rules on fixture diffs, CI trust on fixture check runs, and a real suite
run from a local remote's workflow, through the real stdio server."""

import json
from pathlib import Path

import pytest
import test_build
import yaml
from conftest import EXAMPLES, SHA, pr
from test_build import RUN, edit, up
from test_db import DOCKER, IMAGE

from gatekeeper_tools import ci, registry, triggers, workflows
from gatekeeper_tools.config import RepoConfig
from gatekeeper_tools.github import FixtureGitHub, PrFile

pair = test_build.pair  # the fixture, registered here under its own name

ON_TRIGGER = dict.fromkeys(["gate_check", "semgrep", "hypothesis", "schemathesis", "tla", "ux_grid", "bombadil"], "on_trigger")


def config(repo: str, **change) -> RepoConfig:
	data = yaml.safe_load((EXAMPLES / "acme" / repo / ".gatekeeper" / "config.yml").read_text())
	data["tools"] = ON_TRIGGER | change.pop("tools", {})
	return RepoConfig.model_validate(data | change)


def diff(path: str, *added: str, status: str = "modified") -> PrFile:
	return PrFile(path=path, status=status, patch="@@ -1 +1 @@\n" + "".join(f"+{line}\n" for line in added))


API, WEB = config("api"), config("web")


@pytest.mark.parametrize(
	("tool", "cfg", "files", "fire"),
	[
		("gate_check", API, [diff("app/views.py", "@router.post('/projects')")], True),
		("gate_check", API, [diff("app/api/endpoints/projects.py", "x = 1")], True),
		("gate_check", API, [diff("app/models.py", "name = models.TextField()")], False),
		("gate_check", API, [diff("tests/test_routes.py", "@router.get('/x')")], False),
		("gate_check", WEB, [diff("src/routes/page.tsx", "<div/>")], False),
		("semgrep", API, [diff("app/models.py", "x = 1")], True),
		("semgrep", API, [diff("docs/guide.md", "words"), diff("README.md", "more")], False),
		("hypothesis", API, [diff("app/sync.py", "retries = 3", "attempts += 1", "if attempts > retries:")], True),
		("hypothesis", API, [diff("app/sync.py", "retries = 3", "attempts += 1")], False),
		("hypothesis", API, [diff("app/billing/charge.py", "x = 1")], True),
		("schemathesis", API, [diff("app/schemas/project.py", "class ProjectIn: ...")], True),
		("tla", API, [diff("app/worker.py", "status = 'done'", "state = next_state", "lock.acquire()", "lease.renew()", "retry()")], True),
		("tla", API, [diff("app/models.py", "status = 'done'", "state = 1", "lock", "lease", "retry")], False),
		("tla", API, [diff("app/worker.py", "status = 'done'")], False),
		("ux_grid", WEB, [diff("src/pages/Home.tsx", "<h1/>")], True),
		("ux_grid", WEB, [diff("src/pages/Home.test.tsx", "it()")], False),
		("bombadil", WEB, [diff("src/styles/app.css", "a {}")], True),
		("bombadil", API, [diff("app/page.tsx", "<div/>")], False),
	],
)
def test_each_rule_on_a_fixture_diff(tool, cfg, files, fire):
	assert triggers.decide(tool, cfg, files).fire is fire


def test_switches_and_config_rules_replace_the_built_in_rule():
	route = [diff("app/views.py", "@router.post('/projects')")]
	assert triggers.decide("gate_check", config("api", tools={"gate_check": "off"}), route).why == "off in config"
	always = triggers.decide("semgrep", config("api", tools={"semgrep": "always"}), [])
	assert always.fire and always.why == "always on in config"
	assert triggers.decide("ux_grid", config("api", tools={"ux_grid": "always"}), []).why == "no frontend app"
	custom = config("api", triggers={"gate_check": {"paths": ["app/handlers/*"]}})
	assert not triggers.decide("gate_check", custom, route).fire
	assert triggers.decide("gate_check", custom, [diff("app/handlers/x.py", "y = 1")]).fire
	with pytest.raises(ValueError, match="no tool named"):
		config("api", triggers={"alloy": {"paths": ["*"]}})


def test_a_mixed_repo_reads_each_side_from_its_own_app_dir():
	data = yaml.safe_load((EXAMPLES / "acme" / "api" / ".gatekeeper" / "config.yml").read_text())
	backend = data["apps"]["backend"] | {"dir": "server"}
	frontend = yaml.safe_load((EXAMPLES / "acme" / "web" / ".gatekeeper" / "config.yml").read_text())["apps"]["frontend"] | {"dir": "client"}
	mixed = RepoConfig.model_validate(data | {"apps": {"backend": backend, "frontend": frontend}, "tools": ON_TRIGGER})
	assert triggers.decide("ux_grid", mixed, [diff("client/src/App.tsx", "<div/>")]).fire
	assert not triggers.decide("ux_grid", mixed, [diff("server/templates/x.html", "<p>")]).fire
	assert triggers.decide("gate_check", mixed, [diff("server/app/urls.py", "x")]).fire


HEAD = SHA["a"]


def check(name: str, sha: str = HEAD, conclusion: str | None = "success", status: str = "completed", n: int = 1) -> dict:
	return {"id": n, "name": name, "head_sha": sha, "status": status, "conclusion": conclusion, "details_url": f"https://github.com/acme/api/actions/runs/9{n}/job/{n}"}


def trust(tmp_path: Path, checks: list[dict], jobs=None, logs=None, files=None, ci_config=None) -> ci.Trust:
	data = {"check_runs": {f"acme/api@{HEAD}": checks}, "jobs": jobs or {}, "job_logs": logs or {}}
	(tmp_path / "gh.json").write_text(json.dumps(data))
	return ci.assess(FixtureGitHub(str(tmp_path / "gh.json")), "acme/api", ci_config or API.ci, HEAD, files or [])


def job(n: int, *steps: tuple[str, str]) -> dict:
	return {"id": n, "name": "test", "head_sha": HEAD, "steps": [{"name": s, "conclusion": c} for s, c in steps]}


def test_ci_trust_on_green_checks_lists_what_must_still_run(tmp_path):
	log = "2026-12-09T10:00:00.0000000Z SKIPPED [2] tests/test_slow.py:12: needs redis\n\x1b[31mFAILED tests/test_flaky.py::test_x\x1b[0m\n"
	result = trust(
		tmp_path,
		[check("test (3.12)", n=1), check("lint", n=2), check("deploy-preview", conclusion="failure", n=3)],
		jobs={"acme/api#1": job(1, ("Run unit tests", "success"), ("Run performance tests", "skipped"), ("Build the test database", "skipped"))},
		logs={"acme/api#1": log},
		files=[PrFile(path="tests/test_new.py", status="added"), PrFile(path="tests/test_gone.py", status="removed"), PrFile(path="app/x.py")],
	)
	assert result.trust, result.reasons
	assert result.relied_on == {"91": ["test (3.12)"], "92": ["lint"]}
	assert result.must_run["changed_tests"] == ["tests/test_new.py"]
	assert result.must_run["ci_failed"] == ["tests/test_flaky.py"]
	assert result.must_run["ci_skipped"] == ["tests/test_slow.py"]
	assert result.must_run["skipped_steps"] == ["test (3.12) / Run performance tests"]


@pytest.mark.parametrize(
	("checks", "reason"),
	[
		([check("test (3.12)", sha=SHA["b"], n=1), check("lint", n=2)], "ran on bbbbbbbbbbbb, not the head"),
		([check("test (3.12)", n=1)], "lint: no check run on this SHA"),
		([check("test (3.12)", status="in_progress", conclusion=None, n=1), check("lint", n=2)], "status in_progress"),
		([check("test (3.12)", n=1), check("lint", n=2), check("build", conclusion="failure", n=4)], "build: conclusion failure"),
		([], "no check runs on this SHA"),
	],
)
def test_ci_trust_says_no_trust_for_checks_off_the_head_missing_or_not_green(tmp_path, checks, reason):
	logs = {"acme/api#1": ""}
	jobs = {"acme/api#1": job(1)}
	result = trust(tmp_path, checks, jobs=jobs, logs=logs)
	assert not result.trust and result.relied_on == {}
	assert any(reason in r for r in result.reasons), result.reasons


def test_ci_trust_needs_a_test_job_and_a_readable_log(tmp_path):
	plain = API.ci.model_copy(update={"trust_checks": []})
	assert "no test job" in " ".join(trust(tmp_path, [check("lint", n=2)], ci_config=plain).reasons)
	unreadable = trust(tmp_path, [check("pytest", n=1)], ci_config=plain)
	assert not unreadable.trust and "job log unreadable" in unreadable.reasons[0]


async def test_ci_trust_and_triggers_refuse_a_head_the_run_has_not_checked(env):
	env.github["prs"]["acme/api#1"] = pr("a")
	env.github["check_runs"] = {f"acme/api@{HEAD}": [check("test (3.12)", n=1), check("lint", n=2)]}
	env.github["jobs"] = {"acme/api#1": job(1)}
	env.github["job_logs"] = {"acme/api#1": "== 3 passed in 0.1s =="}
	env.github["files"] = {"acme/api#1": [diff("app/views.py", "@router.get('/x')").model_dump()]}
	created = await env.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}]})
	run = created["data"]["run"]
	out = await env.call("ci_trust", {"run": run, "repo": "acme/api"})
	assert out["ok"] and out["data"]["trust"], out
	assert json.loads(Path(out["artifacts"][0]["path"]).read_text())["sha"] == HEAD
	fired = await env.call("triggers", {"run": run})
	assert fired["data"]["tools"]["gate_check"] == {"fire": True, "why": {"acme/api": "1 word hit(s), 1 needed"}}
	assert fired["data"]["tools"]["bombadil"]["fire"] is False
	env.github["prs"]["acme/api#1"] = pr("b")
	for tool, args in (("ci_trust", {"repo": "acme/api"}), ("triggers", {})):
		moved = await env.call(tool, {"run": run, **args})
		assert moved["refusal"]["code"] == "head_moved", moved
	assert (await env.call("ci_trust", {"run": run, "repo": "acme/web"}))["refusal"]["code"] == "not_found"


WORKFLOW = """
name: ci
on: [pull_request]
env:
  MARK: {mark}
jobs:
  lint:
    runs-on: ubuntu-latest
    steps:
      - run: ruff check .
  test:
    runs-on: ubuntu-latest
    strategy:
      matrix:
        kind: [unit]
    env:
      KIND: ${{{{ matrix.kind }}}}
      TOKEN: ${{{{ secrets.TOKEN }}}}
    steps:
      - uses: actions/checkout@v4
      - name: Install
        run: python -c "open('installed', 'w').write('yes')"
      - name: Tests
        run: python -m pytest -q -p no:cacheprovider tests
"""
TESTS = """import json, os
def test_env():
	with open(os.environ["MARK"], "a") as f:
		f.write(json.dumps({k: os.environ.get(k) for k in ("KIND", "TOKEN", "CI", "TZ", "VENDOR_KEY")}) + "\\n")
	assert open("installed").read() == "yes"
def test_pass():
	pass
def test_fail():
	assert False
import pytest
@pytest.mark.skip
def test_skip():
	pass
"""


@pytest.fixture
def suite_repo(pair):
	mark = pair.root / "mark.jsonl"
	(pair.api.dir / ".github" / "workflows").mkdir(parents=True)
	(pair.api.dir / ".github" / "workflows" / "ci.yml").write_text(WORKFLOW.format(mark=mark))
	(pair.api.dir / "tests").mkdir()
	(pair.api.dir / "tests" / "test_suite.py").write_text(TESTS)
	pair.api.head = pair.api.commit("v2")
	pair.github["prs"]["acme/api#1"] = pair.api.pr()
	pair.mark = mark
	return pair


def runs(mark: Path) -> list[dict]:
	return [json.loads(line) for line in mark.read_text().splitlines()] if mark.exists() else []


async def test_run_tests_runs_a_ci_suite_once_per_sha_in_ci_env(suite_repo):
	env = suite_repo
	assert (await env.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}, {"repo": "acme/web", "number": 2}]}))["ok"]
	await up(env)
	listed = await env.call("run_tests", {"run": RUN, "repo": "acme/api"})
	assert [s["id"] for s in listed["data"]["suites"]] == ["ci/test[kind=unit]"], listed
	assert listed["data"]["suites"][0]["secrets_left_out"] == ["TOKEN (ci:test:env)"]
	args = {"run": RUN, "repo": "acme/api", "suite": "ci/test[kind=unit]"}
	first = await env.call("run_tests", args)
	assert first["ok"] and not first["data"]["reused"], first
	assert first["data"]["exit_code"] == 1 and first["data"]["failed_step"] == "Tests"
	assert first["data"]["counts"] == {"passed": 2, "failed": 1, "errors": 0, "skipped": 1}
	assert runs(env.mark) == [{"KIND": "unit", "TOKEN": None, "CI": "true", "TZ": "UTC", "VENDOR_KEY": None}]
	again = await env.call("run_tests", args)
	assert again["data"]["reused"] and again["data"]["n"] == first["data"]["n"] and len(runs(env.mark)) == 1
	assert "not run again" in again["summary"]
	rerun = await env.call("run_tests", args | {"rerun_reason": "flake check"})
	assert rerun["data"]["n"] == first["data"]["n"] + 1 and len(runs(env.mark)) == 2
	picked = await env.call("run_tests", args | {"selection": ["-k", "test_pass"]})
	assert picked["data"]["counts"] == {"passed": 1, "failed": 0, "errors": 0, "skipped": 0} and picked["data"]["exit_code"] == 0


async def test_run_tests_refuses_a_dotenv_in_the_worktree_and_an_unknown_suite(suite_repo):
	env = suite_repo
	assert (await env.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}, {"repo": "acme/web", "number": 2}]}))["ok"]
	tree = Path((await up(env))["apps"]["api.backend"]["tree"])
	unknown = await env.call("run_tests", {"run": RUN, "repo": "acme/api", "suite": "ci/lint"})
	assert unknown["refusal"]["code"] == "bad_input" and "ci/test[kind=unit]" in unknown["summary"]
	(tree / ".env").write_text("SECRET_FLAG=1\n")
	out = await env.call("run_tests", {"run": RUN, "repo": "acme/api", "suite": "ci/test[kind=unit]"})
	assert out["refusal"]["code"] == "dotenv_present" and runs(env.mark) == []


def test_workflow_matrix_conditions_and_expressions(tmp_path):
	(tmp_path / ".github" / "workflows").mkdir(parents=True)
	(tmp_path / ".github" / "workflows" / "t.yml").write_text(
		"""
defaults: {run: {working-directory: backend}}
jobs:
  test:
    strategy:
      matrix:
        suite: [unit, integration]
        include: [{suite: unit, flags: "-x"}]
    steps:
      - name: Build the integration DB
        if: matrix.suite == 'integration'
        run: psql -f schema.sql
      - name: Tests
        run: uv run pytest -m ${{ matrix.suite }} ${{ matrix.suite == 'unit' && '--cov' || '' }} ${{ github.sha }}
"""
	)
	unit, integration = workflows.suites(tmp_path)
	assert (unit.id, integration.id) == ("t/test[suite=unit,flags=-x]", "t/test[suite=integration]")
	assert [s.name for s in unit.steps] == ["Tests"] and [s.kind for s in integration.steps] == ["setup", "test"]
	assert unit.steps[0].run == "uv run pytest -m unit --cov ${{ github.sha }}" and unit.steps[0].cwd == "backend"
	assert unit.unresolved == ["Tests: ${{ github.sha }}"]
	assert "Build the integration DB: condition false" in unit.not_run[0]


PG_WORKFLOW = """
jobs:
  integration:
    services:
      postgres: {{image: postgres:17}}
    env:
      MARK: {mark}
      DATABASE_URL: postgresql://postgres:postgres@localhost:5432/app_test
      PGHOST: localhost
    steps:
      - name: Tests
        run: python -m pytest -q -s -p no:cacheprovider tests
"""
PG_TESTS = """import os
def test_url():
	print("url", os.environ["DATABASE_URL"])
	open(os.environ["MARK"], "w").write(os.environ["DATABASE_URL"] + " " + os.environ["PGHOST"])
"""


@pytest.mark.skipif(not DOCKER, reason="needs a running docker")
async def test_run_tests_points_ci_postgres_at_a_fresh_run_db(pair):
	env = pair

	def with_db(app):
		app["services"] = [{"name": "postgres", "image": IMAGE}]
		app["db"] = {"migrate": "psql -X -q -c 'CREATE TABLE t (id int)'", "seed": {"strategy": "command", "command": "true"}}

	edit(env, "api", with_db)
	mark = env.root / "mark-pg"
	(env.api.dir / ".github" / "workflows").mkdir(parents=True)
	(env.api.dir / ".github" / "workflows" / "db.yml").write_text(PG_WORKFLOW.format(mark=mark))
	(env.api.dir / "tests").mkdir()
	(env.api.dir / "tests" / "test_db.py").write_text(PG_TESTS)
	env.api.head = env.api.commit("v2")
	env.github["prs"]["acme/api#1"] = env.api.pr()
	assert (await env.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}, {"repo": "acme/web", "number": 2}]}))["ok"]
	await up(env)
	out = await env.call("run_tests", {"run": RUN, "repo": "acme/api", "suite": "db/integration"})
	assert out["ok"] and out["data"]["exit_code"] == 0, out
	run = registry.get(RUN)
	url, host = mark.read_text().split()
	assert url.endswith(f"@127.0.0.1:{run.ports[0]}/{run.db('test')}") and host == "127.0.0.1"
	password = url.split("://postgres:")[1].split("@")[0]
	assert password != "postgres"
	log = Path(out["artifacts"][0]["path"]).read_text()
	assert f"url postgresql://[hidden]@127.0.0.1:{run.ports[0]}/" in log and password not in log
