"""A library app, from a local git remote: it builds, its build is its health, its CI suite runs, and every tool that needs a
live server refuses it by name."""

import pytest
import yaml
from test_build import Remote

from gatekeeper_tools import registry
from gatekeeper_tools.model import RunState

WORKFLOW = """
name: ci
on: [pull_request]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Tests
        run: python -m pytest -q -p no:cacheprovider tests
"""
CODE = "def tidy(text):\n\treturn ' '.join(text.split())\n"
TESTS = "from tidy import tidy\n\ndef test_tidy():\n\tassert tidy(' a  b ') == 'a b'\n"
BUILD = {
	"install": "python3 -c \"open('installed', 'w').write('yes')\"",
	"prebuild": ["python3 -c \"open('prebuilt', 'w').write(open('installed').read())\""],
	"build": "python3 -m py_compile tidy.py",
}
SERVER_TOOLS = {
	"http_as": {"actor": "anon", "method": "GET", "path": "/"},
	"run_script": {"area": "code", "script": "probe.py"},
	"scratch_up": {"repo": "acme/lib", "tag": "x"},
	"gate_check": {"target": "lib"},
	"run_schemathesis": {},
	"ux_grid": {},
	"run_bombadil": {"backend": "scratch:x"},
}


@pytest.fixture
def lib(env, monkeypatch):
	env.vars["GATEKEEPER_GIT_REMOTE"] = str(env.root / "remotes" / "{slug}")
	for key, value in env.vars.items():
		monkeypatch.setenv(key, value)
	remote = Remote(env.root, "acme/lib", 1)
	(remote.dir / ".github" / "workflows").mkdir(parents=True)
	(remote.dir / ".github" / "workflows" / "ci.yml").write_text(WORKFLOW)
	(remote.dir / "tidy.py").write_text(CODE)
	(remote.dir / "tests").mkdir()
	(remote.dir / "tests" / "test_tidy.py").write_text(TESTS)
	remote.head = remote.commit("v2")
	clone = env.root / "clones" / "lib"
	(clone / ".gatekeeper").mkdir(parents=True)
	config = {"version": 1, "workspace": "acme", "repo": "acme/lib", "name": "lib", "base_branch": {"default": "main"},
		"apps": {"library": {"role": "library", "build": BUILD}}}
	(clone / ".gatekeeper" / "config.yml").write_text(yaml.safe_dump(config))
	env.machine = {"repos": {"acme/lib": str(clone)}}
	env.github["prs"]["acme/lib#1"] = remote.pr()
	env.remote = remote
	return env


async def test_a_library_builds_passes_health_runs_its_tests_and_refuses_server_tools(lib):
	created = await lib.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/lib", "number": 1}]})
	assert created["ok"], created
	run = created["data"]["run"]

	up = await lib.call("build_up", {"run": run})
	assert up["ok"], up
	built = up["data"]["apps"]["lib.library"]
	assert built["url"] is None and set(built["seconds"]) == {"install", "prebuild0", "build"}, built
	assert (registry.get(run).folder / "src" / "lib-head" / "prebuilt").read_text() == "yes"
	assert registry.procs(run) == []

	health = await lib.call("health", {"run": run})
	assert health["data"]["pass"], health
	assert [(c["name"], c["ok"]) for c in health["data"]["checks"]] == [("lib.library.built", True)]
	assert registry.get(run).state == RunState.healthy

	suite = await lib.call("run_tests", {"run": run, "repo": "acme/lib", "suite": "ci/test"})
	assert suite["ok"] and suite["data"]["exit_code"] == 0, suite
	assert suite["data"]["counts"]["passed"] == 1

	for tool, args in SERVER_TOOLS.items():
		out = await lib.call(tool, {"run": run, **args})
		assert out["refusal"]["code"] == "no_server" and "lib.library is a library app" in out["summary"], (tool, out)

	marker = registry.get(run).folder / "state" / "head.lib.library.built"
	marker.write_text(lib.remote.base)
	stale = await lib.call("health", {"run": run})
	assert not stale["data"]["pass"] and "last built at" in stale["summary"], stale
