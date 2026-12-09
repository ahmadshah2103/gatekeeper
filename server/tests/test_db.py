"""A run's databases, seed, and health, against a real Postgres container."""

import shutil
import subprocess

import pytest
import yaml
from conftest import pr

from gatekeeper_tools import registry, services
from gatekeeper_tools.model import Refused, RunState

DOCKER = shutil.which("docker") is not None and subprocess.run(["docker", "info"], capture_output=True, check=False).returncode == 0
pytestmark = pytest.mark.skipif(not DOCKER, reason="needs a running docker")

IMAGE = "postgres:17-alpine"
RUN = "acme-api1-r1"
MIGRATE = "psql -X -q -v ON_ERROR_STOP=1 -c 'CREATE TABLE orgs (id int PRIMARY KEY, plan text); CREATE TABLE notes (id int GENERATED ALWAYS AS IDENTITY, body text)'"
SEED = "psql -X -q -1 -v ON_ERROR_STOP=1 -c \"INSERT INTO orgs VALUES (1, 'free'), (2, 'paid'), (3, 'paid'); INSERT INTO notes (body) VALUES ('a')\""


@pytest.fixture
def pg(env, monkeypatch):
	"""The acme api on plain Postgres with a psql migrate and seed. Removes this home's containers afterwards."""
	for key, value in env.vars.items():
		monkeypatch.setenv(key, value)
	clone = env.root / "clones" / "api"
	subprocess.run(["git", "init", "-q", str(clone)], check=True)
	(clone / "probes").mkdir()
	(clone / "probes" / "paid.sql").write_text("SELECT count(*) FROM orgs WHERE plan = 'paid'")
	path = env.config_path("api")
	data = yaml.safe_load(path.read_text())
	app = data["apps"]["backend"]
	app["services"] = [{"name": "postgres", "image": IMAGE}]
	app["db"] = {"migrate": MIGRATE, "seed": {"strategy": "command", "command": SEED}, "probes": [{"name": "paid", "sql_file": "probes/paid.sql", "expect": "2"}]}
	path.write_text(yaml.safe_dump(data))
	env.github["prs"]["acme/api#1"] = pr("a")
	yield env
	services.down()


async def ready(env) -> dict:
	"""Create the run and build, migrate, and seed its main DB. Returns the seed result."""
	assert (await env.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}]}))["ok"]
	for tool in ("db_build", "db_migrate", "seed"):
		out = await env.call(tool, {"run": RUN, "repo": "acme/api"})
		assert out["ok"], out
	return out


def admin(sql: str, db: str) -> None:
	container = services.docker("ps", "--format", "{{.Names}}", "--filter", f"label=gatekeeper.run={RUN}").stdout.decode().split()[0]
	services.docker("exec", container, "psql", "-U", "postgres", "-d", db, "-c", sql)


async def test_build_migrate_seed_then_health_passes_and_moves_the_run_on(pg):
	out = await ready(pg)
	assert out["data"]["counts"] == {"public.orgs": 3, "public.notes": 1}
	assert out["data"]["actors"]["owner"] == "owner@acme.test"
	again = await pg.call("db_build", {"run": RUN, "repo": "acme/api"})
	assert again["summary"].endswith("already there")
	registry.advance(RUN, RunState.prepped)
	registry.advance(RUN, RunState.built)
	report = await pg.call("health", {"run": RUN})
	assert report["data"]["pass"], report
	names = {c["name"] for c in report["data"]["checks"]}
	assert names == {"api.backend.db-up", "api.backend.db-read-only", "api.backend.probe-paid"}
	read_only = next(c for c in report["data"]["checks"] if c["name"].endswith("db-read-only"))
	assert read_only["detail"] == f"{registry.get(RUN).db_prefix}ro sees all 3 rows of public.orgs; INSERT and UPDATE denied"
	assert registry.get(RUN).state == RunState.healthy


async def test_health_before_build_refuses_with_bad_state(pg):
	await ready(pg)
	out = await pg.call("health", {"run": RUN})
	assert out["ok"] is False and out["refusal"]["code"] == "bad_state"


async def test_health_fails_when_the_helper_role_can_write(pg):
	await ready(pg)
	registry.advance(RUN, RunState.prepped)
	registry.advance(RUN, RunState.built)
	run = registry.get(RUN)
	admin(f"GRANT INSERT ON orgs TO {run.db_prefix}ro", run.db("main"))
	report = await pg.call("health", {"run": RUN})
	assert report["data"]["pass"] is False
	assert "may write to public.orgs" in report["summary"]
	assert registry.get(RUN).state == RunState.built


async def test_a_wrong_probe_fails_with_what_it_got(pg):
	await ready(pg)
	registry.advance(RUN, RunState.prepped)
	registry.advance(RUN, RunState.built)
	(pg.root / "clones" / "api" / "probes" / "paid.sql").write_text("SELECT count(*) FROM orgs")
	report = await pg.call("health", {"run": RUN})
	assert "probe-paid: expected '2', got '3'" in report["summary"]


async def test_restore_onto_a_held_db_names_the_holder_unless_forced(pg):
	await ready(pg)
	dump = await pg.call("db_dump", {"run": RUN, "repo": "acme/api"})
	assert dump["ok"] and dump["artifacts"][0]["bytes"] > 0
	run = registry.get(RUN)
	container = services.docker("ps", "--format", "{{.Names}}", "--filter", f"label=gatekeeper.run={RUN}").stdout.decode().split()[0]
	services.docker("exec", "-d", container, "psql", "-U", "postgres", "-d", run.db("main"), "-c", "SELECT pg_sleep(60)")
	args = {"run": RUN, "repo": "acme/api", "source": dump["artifacts"][0]["path"]}
	for _ in range(20):
		held = await pg.call("db_restore", args)
		if not held["ok"]:
			break
	assert held["refusal"]["code"] == "busy" and "app psql" in held["summary"], held
	forced = await pg.call("db_restore", {**args, "force": True})
	assert forced["ok"] and "4 rows" in forced["summary"], forced


async def test_clone_copies_and_drop_reaches_only_the_run_prefix(pg):
	await ready(pg)
	assert (await pg.call("db_clone", {"run": RUN, "repo": "acme/api", "source": "main", "target": "scratch1"}))["ok"]
	assert (await pg.call("db_drop", {"run": RUN, "repo": "acme/api", "suffix": "scratch1"}))["summary"].endswith("dropped")
	for suffix in ("postgres; DROP DATABASE postgres", "../main", "Main"):
		out = await pg.call("db_drop", {"run": RUN, "repo": "acme/api", "suffix": suffix})
		assert out["refusal"]["code"] == "bad_input", out
	with pytest.raises(Refused):
		registry.get(RUN).db("main").parse(registry.get(RUN), "postgres")
