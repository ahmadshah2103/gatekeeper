"""run_scratch_test: a proofs-folder test run inside the head checkout with the repo's own fixtures, leaving nothing behind."""

import fcntl
import subprocess

from test_ledger import finding
from test_runners import RUN, checked_out, to_helpers_and_record, venv, wrapper

from gatekeeper_tools import worktrees

COUNTER = "def spend(balance, charge):\n    return balance - charge\n"
CONFTEST = "import pytest\n\n\n@pytest.fixture\ndef start_balance():\n    return 10\n"
PYPROJECT = '[tool.pytest.ini_options]\npythonpath = ["."]\n'
SCRATCH = """import os

import counter


def test_spend_within_balance(start_balance):
    assert os.environ["TOY_FLAG"] == "on" and os.environ["CI"] == "true"
    assert counter.spend(start_balance, 4) == 6


def test_overspend_stops_at_zero(start_balance):
    assert counter.spend(start_balance, 15) >= 0
"""


def with_env(app):
	app.pop("db")
	app.pop("services")
	app["build"]["env"] = {"TOY_FLAG": "on"}


async def scratch_run(env, monkeypatch):
	python = venv(env.root / "appvenv", "pytest")
	head = {"counter.py": COUNTER, "tests/conftest.py": CONFTEST, "pyproject.toml": PYPROJECT, ".venv/bin/python": wrapper(str(python))}
	run = await checked_out(env, monkeypatch, {"counter.py": COUNTER}, head, with_env)
	scratch = run.folder / "proofs" / "code" / "scratch" / "tests"
	scratch.mkdir(parents=True)
	(scratch / "test_spend.py").write_text(SCRATCH)
	return run, worktrees.path(run, "api", "head")


def dirt(tree):
	return subprocess.run(["git", "status", "--porcelain", "--untracked-files=all", "--ignored"], cwd=tree, capture_output=True, text=True, check=True).stdout


async def scratch(env, **args):
	return await env.call("run_scratch_test", {"run": RUN, "test": "proofs/code/scratch/tests/test_spend.py", **args})


async def test_a_scratch_test_uses_the_repos_fixtures_leaves_nothing_and_its_log_is_a_proof(env, monkeypatch):
	run, tree = await scratch_run(env, monkeypatch)
	out = await scratch(env)
	assert out["ok"] and out["data"]["status"] == "failed", out
	data = out["data"]
	assert data["ran_as"] == "tests/gkscratch_test_spend.py" and data["counts"] == {"passed": 1, "failed": 1, "errors": 0, "skipped": 0}
	assert data["proof"].startswith("proofs/code/out/test_spend-") and "test_overspend_stops_at_zero" in (run.folder / data["proof"]).read_text()
	assert dirt(tree) == "" and data["removed"] == []
	bug = finding(verification="tested", location={"path": "counter.py", "line": 2, "on_diff": True}, proven_at=data["proven_at"],
		proof=[{"path": data["proof"]}])
	assert await to_helpers_and_record(env, bug) == "graded"


async def test_a_copy_left_by_a_crash_is_removed_and_a_held_worktree_refuses(env, monkeypatch):
	run, tree = await scratch_run(env, monkeypatch)
	left = tree / "tests" / "gkscratch_test_spend.py"
	left.write_text("raise SystemExit('a crashed call left this')\n")
	(run.folder / "state").mkdir(exist_ok=True)
	(run.folder / "state" / "api-head.copy").write_text(str(left))
	out = await scratch(env, place="tests")
	assert out["ok"] and out["data"]["counts"]["passed"] == 1 and dirt(tree) == "", out
	with (run.folder / "state" / "api-head.lock").open("a+") as held:
		fcntl.flock(held, fcntl.LOCK_EX)
		held.write("pid 1 run_tests unit")
		held.flush()
		busy = await scratch(env)
	assert busy["refusal"]["code"] == "busy" and "run_tests unit" in busy["summary"], busy
	(run.folder / "proofs" / "code" / "notes.txt").write_text("x")
	assert (await scratch(env, test="proofs/code/notes.txt"))["refusal"]["code"] == "bad_input"
	assert (await scratch(env, place="../.."))["refusal"]["code"] == "bad_input"
