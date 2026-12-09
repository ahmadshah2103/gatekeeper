import json
import os
import sqlite3

import mcp.types as t
import pytest
from conftest import pr
from mcp.client.client import Client
from test_ledger import API, PATCH, WEB, finding, start

from gatekeeper_tools import github
from gatekeeper_tools.model import PrRef
from gatekeeper_tools.server import mcp


class Person:
	"""Answers the approval prompt the same way every time, and keeps every prompt it was shown."""

	def __init__(self, action="accept", content=None):
		self.action, self.content, self.shown = action, content, []

	async def __call__(self, context, params):
		self.shown.append(params.message)
		content = self.content
		if content is None and self.action == "accept":
			content = {"approve": True, "payload_sha256": params.requested_schema["properties"]["payload_sha256"]["default"]}
		return t.ElicitResult(action=self.action, content=content)


async def call(env, tool, args, mode="auto", person=None):
	"""The server in process (2026-07-28 or the older protocol), or the real server over stdio."""
	options = {"elicitation_callback": person} if person else {}
	if mode == "stdio":
		return await env.call(tool, args, **options)
	env.save()
	async with Client(mcp, mode=mode, **options) as client:
		result = await client.call_tool(tool, args)
	return result.structured_content or json.loads(result.content[0].text)


async def drafted(env, monkeypatch, *found, prs=(API,), draft=None):
	"""A run graded on `found`, with a draft for each PR in `draft` (default: every PR)."""
	run = await start(env, monkeypatch, *prs)
	env.github["files"] = {"acme/api#142": [{"path": "app/seats.py", "patch": PATCH}]}
	for f in found:
		assert (await call(env, "record_finding", {"run": run, "finding": f}))["ok"]
	assert (await call(env, "ledger_merge", {"run": run, "areas": {"code": "ran"}}))["ok"]
	keys = [f"{p['repo']}#{p['number']}" for p in prs]
	assert (await call(env, "verdict", {"run": run, "claim": dict.fromkeys(keys, "proven")}))["ok"]
	drafts = {}
	for p in prs if draft is None else draft:
		out = await call(env, "draft_review", {"run": run, **p})
		assert out["ok"], out
		drafts[f"{p['repo']}#{p['number']}"] = out["data"]
	return run, drafts


def posts(env) -> list[dict]:
	path = env.root / "github.posts.json"
	return json.loads(path.read_text()) if path.exists() else []


async def state(env, run):
	return (await call(env, "run_status", {"run": run}))["data"]["state"]


async def refused(env, args, person=None, mode="auto"):
	out = await call(env, "post_review", args, mode, person)
	assert out["ok"] is False, out
	assert posts(env) == []
	return out["refusal"]["code"]


async def test_post_review_demands_user_interaction():
	async with Client(mcp) as client:
		tools = (await client.list_tools()).tools
	tool = next(tool for tool in tools if tool.name == "post_review")
	assert tool.meta["anthropic/requiresUserInteraction"] is True
	assert set(tool.input_schema["properties"]) == {"run", "repo", "number", "event"}


@pytest.mark.parametrize("mode", ["auto", "legacy", "stdio"])
async def test_an_approved_review_posts_once_and_a_second_call_returns_it(env, monkeypatch, mode):
	run, drafts = await drafted(env, monkeypatch, finding())
	d = drafts["acme/api#142"]
	person = Person()
	out = await call(env, "post_review", {"run": run, **API}, mode, person)
	assert out["ok"], out
	prompt = person.shown[-1]
	assert "Event: REQUEST_CHANGES" in prompt and "Inline comments: 1" in prompt and f"Payload sha256: {d['payload_sha256']}" in prompt
	[sent] = posts(env)
	assert json.loads(sent["request"]) == {
		"commit_id": d["commit_id"],
		"body": d["body"],
		"comments": d["comments"],
		"event": "REQUEST_CHANGES",
	}
	assert out["data"]["url"] == sent["review"]["url"] and out["data"]["head_sha"] == d["commit_id"]
	assert await state(env, run) == "posted"
	again = await call(env, "post_review", {"run": run, **API}, mode)
	assert again["ok"] and again["data"]["already_posted"] and again["data"]["url"] == out["data"]["url"]
	assert len(posts(env)) == 1


async def test_refuses_unless_the_run_is_drafted_or_approved(env, monkeypatch):
	run, _ = await drafted(env, monkeypatch, draft=[])
	assert await state(env, run) == "graded"
	assert await refused(env, {"run": run, **API}, Person()) == "bad_state"


async def test_refuses_a_pr_without_a_draft(env, monkeypatch):
	run, _ = await drafted(env, monkeypatch, prs=(API, WEB), draft=[API])
	assert await refused(env, {"run": run, **WEB}, Person()) == "not_found"


async def test_refuses_when_the_head_moved_since_the_draft_without_asking(env, monkeypatch):
	run, _ = await drafted(env, monkeypatch)
	env.github["prs"]["acme/api#142"] = pr("c")
	person = Person()
	assert await refused(env, {"run": run, **API}, person) == "head_moved"
	assert person.shown == []


async def test_refuses_when_the_stored_payload_no_longer_matches_its_hash(env, monkeypatch):
	run, _ = await drafted(env, monkeypatch, finding())
	with sqlite3.connect(env.root / "runs" / run / "ledger.sqlite") as db:
		db.execute("UPDATE drafts SET payload = replace(payload, 'Seat count', 'Seat cnt')")
	assert await refused(env, {"run": run, **API}, Person()) == "hash_mismatch"


@pytest.mark.parametrize("mode", ["auto", "stdio"])
async def test_refuses_when_the_client_cannot_ask(env, monkeypatch, mode):
	run, _ = await drafted(env, monkeypatch)
	assert await refused(env, {"run": run, **API}, mode=mode) == "no_elicitation"


ANSWERS = {
	"declined": Person("decline"),
	"cancelled": Person("cancel"),
	"not_confirmed": Person("accept", {"approve": False}),
	"approval_mismatch": Person("accept", {"approve": True, "payload_sha256": "0" * 64}),
}


@pytest.mark.parametrize("code", ANSWERS)
async def test_refuses_anything_but_an_approval_of_this_hash(env, monkeypatch, code):
	run, _ = await drafted(env, monkeypatch)
	assert await refused(env, {"run": run, **API}, ANSWERS[code]) == code
	assert await state(env, run) == "drafted"


async def test_own_pr_refuses_request_changes_and_posts_a_comment(env, monkeypatch):
	run, _ = await drafted(env, monkeypatch, finding())
	env.github["login"] = "dev"
	assert await refused(env, {"run": run, **API}, Person()) == "own_pr"
	out = await call(env, "post_review", {"run": run, **API, "event": "COMMENT"}, person=Person())
	assert out["ok"], out
	assert json.loads(posts(env)[0]["request"])["event"] == "COMMENT"


async def test_refuses_an_event_the_verdict_does_not_give(env, monkeypatch):
	run, _ = await drafted(env, monkeypatch, finding())
	assert await refused(env, {"run": run, **API, "event": "APPROVE"}, Person()) == "bad_input"


async def test_a_review_that_landed_unrecorded_is_returned_not_posted_again(env, monkeypatch):
	run, drafts = await drafted(env, monkeypatch)
	url = "https://github.com/acme/api/pull/142#pullrequestreview-9"
	env.github["reviews"] = {"acme/api#142": [{"id": 9, "url": url, "body": drafts["acme/api#142"]["body"]}]}
	person = Person()
	out = await call(env, "post_review", {"run": run, **API}, person=person)
	assert out["ok"] and out["data"]["already_posted"] and out["data"]["url"] == url
	assert posts(env) == [] and person.shown == []
	assert await state(env, run) == "posted"


async def test_a_paired_run_is_posted_once_every_pr_has_its_review(env, monkeypatch):
	run, _ = await drafted(env, monkeypatch, prs=(API, WEB))
	assert (await call(env, "post_review", {"run": run, **API}, person=Person()))["ok"]
	assert await state(env, run) == "approved"
	assert (await call(env, "post_review", {"run": run, **WEB}, person=Person()))["ok"]
	assert await state(env, run) == "posted"
	assert [p["pr"] for p in posts(env)] == ["acme/api#142", "acme/web#77"]


async def test_a_paired_run_redrafts_the_waiting_pr_but_not_the_posted_one(env, monkeypatch):
	run, _ = await drafted(env, monkeypatch, prs=(API, WEB))
	assert (await call(env, "post_review", {"run": run, **API}, person=Person()))["ok"]
	again = await call(env, "draft_review", {"run": run, **WEB})
	assert again["ok"], again
	assert await state(env, run) == "approved"
	posted = await call(env, "draft_review", {"run": run, **API})
	assert (posted["ok"], posted["refusal"]["code"]) == (False, "bad_state")
	assert (await call(env, "post_review", {"run": run, **WEB}, person=Person()))["ok"]
	assert await state(env, run) == "posted"


async def test_gh_cli_sends_the_request_on_stdin_never_on_argv(tmp_path, monkeypatch):
	fake = tmp_path / "bin" / "gh"
	fake.parent.mkdir()
	fake.write_text(
		f'#!/bin/sh\nprintf "%s\\n" "$@" > {tmp_path}/argv\ncat > {tmp_path}/stdin\n'
		'echo \'{"id": 5, "html_url": "https://github.com/acme/api/pull/142#pullrequestreview-5"}\'\n'
	)
	fake.chmod(0o755)
	monkeypatch.setenv("PATH", f"{fake.parent}:{os.environ['PATH']}")
	request = json.dumps({"commit_id": "a" * 40, "body": "review body", "comments": [], "event": "COMMENT"})
	review = github.GhCli().post_review(PrRef(repo="acme/api", number=142), request)
	assert review.id == 5
	assert (tmp_path / "stdin").read_text() == request
	argv = (tmp_path / "argv").read_text().split()
	assert argv == ["api", "--method", "POST", "repos/acme/api/pulls/142/reviews", "--input", "-"]
