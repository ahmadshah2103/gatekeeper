"""Teardown and gc, on runs built from local git remotes."""

import os

from test_build import RUN, pair, up  # noqa: F401

from gatekeeper_tools import registry
from gatekeeper_tools.model import ProcRow, RunState

PRS = [{"repo": "acme/api", "number": 1}, {"repo": "acme/web", "number": 2}]


async def test_teardown_twice_converges_and_keeps_the_proofs(pair):  # noqa: F811
	assert (await pair.call("run_create", {"workspace": "acme", "prs": PRS}))["ok"]
	await up(pair)
	run = registry.get(RUN)
	(run.folder / "proofs" / "security").mkdir(parents=True)
	(run.folder / "proofs" / "security" / "replay.txt").write_text("403 as attacker")
	first = await pair.call("run_teardown", {"run": RUN})
	assert first["data"]["ok"], first
	assert sorted(first["data"]["stopped"]) == ["head.api.backend.web", "head.web.frontend.web"]
	assert sorted(first["data"]["worktrees"]) == ["api-head", "web-head"]
	assert registry.get(RUN).state == RunState.torn_down
	assert not (run.folder / "src").exists() and (run.folder / "proofs" / "security" / "replay.txt").exists()
	assert all(registry.port_free(p) for p in run.ports)
	second = await pair.call("run_teardown", {"run": RUN})
	assert second["data"]["ok"] and second["data"]["stopped"] == [] and second["data"]["worktrees"] == []


async def test_teardown_never_signals_its_own_ancestors(pair):  # noqa: F811
	assert (await pair.call("run_create", {"workspace": "acme", "prs": PRS}))["ok"]
	mine = os.getpgid(0)
	registry.proc_add(ProcRow(run=RUN, kind="head.api.backend.web", pgid=mine, lstart="", port=None, log="-"))
	out = await pair.call("run_teardown", {"run": RUN})
	assert out["data"]["not_signalled"] == ["head.api.backend.web"]
	assert out["data"]["ok"] and registry.procs(RUN) == []


async def test_gc_removes_ended_run_folders_beyond_keep_and_spares_active_runs(pair):  # noqa: F811
	assert (await pair.call("run_create", {"workspace": "acme", "prs": PRS}))["ok"]
	assert (await pair.call("run_teardown", {"run": RUN}))["data"]["ok"]
	second = await pair.call("run_create", {"workspace": "acme", "prs": PRS})
	assert second["ok"], second
	out = await pair.call("gc", {"keep": 0})
	assert out["data"]["run_folders_removed"] == [RUN]
	assert not registry.get(RUN).folder.exists() and registry.get(second["data"]["run"]).folder.exists()
