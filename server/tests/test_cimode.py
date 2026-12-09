import asyncio
import json
import os
import subprocess

import pytest
from conftest import SERVER_DIR, pr
from test_ledger import API, WEB, finding
from test_post import Person, call, drafted, posts, refused, state

TOKEN = "Bearer ghp_0123456789abcdefABCDEF0123456789abcd"


async def ci_run(env, monkeypatch, *found):
	"""A run reviewed and drafted in CI, as GitHub Actions run 4242 would."""
	env.vars |= {"GATEKEEPER_CI": "1", "GATEKEEPER_CI_OUT": str(env.root / "artifact")}
	monkeypatch.setenv("GITHUB_RUN_ID", "4242")
	return await drafted(env, monkeypatch, *found)


def own_machine(env, monkeypatch):
	"""Move to the person's machine: its own registry and run folders, the same GitHub, and no CI flag."""
	env.vars = {k: v for k, v in env.vars.items() if k != "GATEKEEPER_CI"}
	env.vars |= {"GATEKEEPER_HOME": str(env.root / "mine" / "home"), "GATEKEEPER_RUNS": str(env.root / "mine" / "runs")}
	monkeypatch.delenv("GATEKEEPER_CI")
	for key, value in env.vars.items():
		monkeypatch.setenv(key, value)


async def imported(env, monkeypatch, *found):
	run, drafts = await ci_run(env, monkeypatch, *found)
	own_machine(env, monkeypatch)
	out = await call(env, "ci_import", {"path": str(env.root / "artifact")})
	assert out["ok"], out
	return run, out["data"], drafts


@pytest.mark.parametrize("mode", ["auto", "stdio"])
async def test_ci_mode_refuses_to_post_even_an_approved_draft(env, monkeypatch, mode):
	run, _ = await ci_run(env, monkeypatch, finding())
	person = Person()
	assert await refused(env, {"run": run, **API}, person, mode) == "ci_mode"
	assert person.shown == []
	assert await state(env, run) == "drafted"


async def test_ci_mode_writes_each_draft_to_the_artifact(env, monkeypatch):
	run, drafts = await ci_run(env, monkeypatch, finding())
	d = drafts["acme/api#142"]
	folder = env.root / "artifact" / run
	manifest = json.loads((folder / "manifest.json").read_text())
	assert manifest["run"] == run and manifest["actions"]["run_id"] == "4242"
	assert manifest["drafts"]["acme/api#142"] | {"file": None} == {
		"draft": d["draft"], "payload_sha256": d["payload_sha256"], "suggested_event": "REQUEST_CHANGES", "file": None,
	}
	readable = (folder / manifest["drafts"]["acme/api#142"]["file"]).read_text()
	assert d["body"].split("\n\n<!--")[0] in readable and "app/seats.py:10-12" in readable


async def test_ci_export_adds_the_briefing_with_secrets_hidden(env, monkeypatch):
	run, _ = await ci_run(env, monkeypatch)
	(env.root / "runs" / run / "briefing.md").write_text(f"# Briefing\n\nAuthorization: {TOKEN}\n")
	argv = ["uv", "run", "--quiet", "--frozen", "--project", str(SERVER_DIR), "gatekeeper-tools", "ci-export"]
	out = await asyncio.to_thread(subprocess.run, argv, env={**os.environ, **env.vars}, capture_output=True, text=True, check=True)
	assert out.stdout.split() == [str(env.root / "artifact" / run)]
	briefing = (env.root / "artifact" / run / "briefing.md").read_text()
	assert briefing.startswith("# Briefing") and TOKEN.split()[1] not in briefing


async def test_an_imported_ci_run_posts_from_here_after_the_head_check_and_approval(env, monkeypatch):
	ci, data, drafts = await imported(env, monkeypatch, finding())
	d = drafts["acme/api#142"]
	run = data["run"]
	assert run == f"ci4242-{ci}" and data["state"] == "drafted"
	person = Person()
	out = await call(env, "post_review", {"run": run, **API}, person=person)
	assert out["ok"], out
	assert f"Payload sha256: {d['payload_sha256']}" in person.shown[-1]
	[sent] = posts(env)
	assert json.loads(sent["request"]) == {"commit_id": d["commit_id"], "body": d["body"], "comments": d["comments"], "event": "REQUEST_CHANGES"}
	assert await state(env, run) == "posted"
	again = await call(env, "ci_import", {"path": str(env.root / "artifact" / ci)})
	assert again["ok"] and again["data"]["run"] == run and again["data"]["state"] == "posted"
	assert (await call(env, "post_review", {"run": run, **API}, person=person))["data"]["already_posted"]
	assert len(posts(env)) == 1


async def test_an_imported_run_refuses_a_moved_head_without_asking(env, monkeypatch):
	_, data, _ = await imported(env, monkeypatch)
	env.github["prs"]["acme/api#142"] = pr("c")
	person = Person()
	assert await refused(env, {"run": data["run"], **API}, person) == "head_moved"
	assert person.shown == []


async def test_an_imported_run_takes_no_run_slot(env, monkeypatch):
	await imported(env, monkeypatch)
	env.github["prs"]["acme/web#77"] = pr("b")
	out = await call(env, "run_create", {"workspace": "acme", "prs": [WEB]})
	assert out["ok"], out


async def test_import_refuses_an_artifact_whose_manifest_and_ledger_disagree(env, monkeypatch):
	ci, _ = await ci_run(env, monkeypatch)
	own_machine(env, monkeypatch)
	path = env.root / "artifact" / ci / "manifest.json"
	good = path.read_text()
	manifest = json.loads(good)
	manifest["drafts"]["acme/api#142"]["payload_sha256"] = "0" * 64
	path.write_text(json.dumps(manifest))
	out = await call(env, "ci_import", {"path": str(path.parent)})
	assert (out["ok"], out["refusal"]["code"]) == (False, "hash_mismatch")
	assert not (env.root / "mine" / "runs" / f"ci4242-{ci}").exists()
	path.write_text(good)
	assert (await call(env, "ci_import", {"path": str(path.parent)}))["ok"]


async def test_import_refuses_a_folder_without_one_run(env, monkeypatch, tmp_path):
	out = await call(env, "ci_import", {"path": str(tmp_path / "empty")})
	assert (out["ok"], out["refusal"]["code"]) == (False, "not_found")
