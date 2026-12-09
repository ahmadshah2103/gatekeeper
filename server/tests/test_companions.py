"""A frontend PR alone: the run also builds the backend its profile pairs with, at that backend's base branch tip."""

import pytest
import yaml
from test_build import get, pair  # noqa: F401 - pair is a fixture

from gatekeeper_tools import procs, registry

RUN = "acme-web2-r1"


def top(env, repo, change):
	path = env.config_path(repo)
	data = yaml.safe_load(path.read_text())
	change(data)
	path.write_text(yaml.safe_dump(data))


@pytest.fixture
def alone(pair):  # noqa: F811
	"""The pair fixture with only the frontend PR open, and the backend's base branch one commit behind its main."""
	top(pair, "api", lambda data: data["base_branch"].update(default="base-branch"))
	del pair.github["prs"]["acme/api#1"]
	yield pair
	for run in (RUN, "acme-web0-r1"):
		for row in registry.procs(run):
			procs.stop(row, [], grace=2)


async def test_a_frontend_pr_alone_builds_its_paired_backend_at_the_base_tip(alone):
	assert (await alone.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/web", "number": 2}]}))["ok"]
	out = await alone.call("build_up", {"run": RUN})
	assert out["ok"], out
	api, web = out["data"]["apps"]["api.backend"], out["data"]["apps"]["web.frontend"]
	assert api["companion"] and not web["companion"] and "not reviewed" in out["summary"]
	assert api["sha"] == alone.api.base and get(api["url"] + "/")["version"] == "base"
	assert get(web["url"] + "/")["API_ORIGIN"] == api["url"]
	health = await alone.call("health", {"run": RUN})
	assert health["data"]["pass"], health
	assert {c["name"] for c in health["data"]["checks"]} == {"proc-head.api.backend.web", "proc-head.web.frontend.web"}
	again = await alone.call("build_up", {"run": RUN})
	assert not any(a["rebuilt"] for a in again["data"]["apps"].values()), again
	reviewed = await alone.call("gate_check", {"run": RUN})
	assert reviewed["refusal"]["code"] == "bad_input" and "acme/api" not in reviewed["summary"], reviewed


async def test_a_backend_outside_pairs_with_is_refused_by_name(alone):
	top(alone, "web", lambda data: data.pop("pairs_with"))
	assert (await alone.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/web", "number": 2}]}))["ok"]
	out = await alone.call("build_up", {"run": RUN})
	assert out["refusal"]["code"] == "not_configured" and "${URL:api}" in out["summary"] and "pairs_with" in out["summary"], out


async def test_setup_validate_smokes_a_frontend_repo(alone):
	out = await alone.call("setup_validate", {"workspace": "acme", "repo": "acme/web"})
	assert out["ok"] and out["data"]["passed"], out
	steps = {s["name"]: s for s in out["data"]["steps"]}
	assert steps["build"]["status"] == "ok" and "api.backend" in steps["build"]["detail"], steps["build"]
	assert steps["health"]["status"] == "ok" and steps["teardown"]["status"] == "ok"
