"""The sanitized example profile loads through the real loader, as a whole config folder."""

import subprocess
import sys

from conftest import EXAMPLES

from gatekeeper_tools.config import load_workspace

KESTREL = EXAMPLES / "kestrel"


def test_kestrel_example_loads_as_a_config_folder(monkeypatch):
	monkeypatch.setenv("GATEKEEPER_CONFIG", str(KESTREL))
	ws = load_workspace("kestrel")
	api, web = ws.repo("kestrel-labs/kestrel-api"), ws.repo("kestrel-labs/kestrel-web")
	assert api.profile_dir == KESTREL / "workspaces" / "kestrel" / "kestrel-labs__kestrel-api" / "profile"
	assert (api.config.name, web.config.name) == ("api", "web")
	assert [p.repo for p in api.config.pairs_with] == ["kestrel-labs/kestrel-web"]
	backend, frontend = api.config.apps["api"], web.config.apps["web"]
	assert {s.name for s in backend.services} == {"postgres", "redis"}
	assert backend.actors.free_actor == "free-owner" and backend.gates.control.free_actor_status == 402
	assert frontend.adapters == ["nextjs"] and frontend.dir == "apps/web"


def test_placeholder_seed_runs_and_changes_nothing():
	seed = KESTREL / "workspaces" / "kestrel" / "kestrel-labs__kestrel-api" / "profile" / "seed" / "seed.py"
	out = subprocess.run([sys.executable, str(seed)], capture_output=True, text=True, check=True).stdout
	assert all(line.startswith("-- PLACEHOLDER") for line in out.splitlines()[:-1])
	assert out.splitlines()[-1] == "SELECT 1;"
