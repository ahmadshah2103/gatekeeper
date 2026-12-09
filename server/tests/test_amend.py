"""amend_finding: changing a finding after grading drops the grading, sends the run back to merged, and keeps an audit row."""

from test_ledger import API, CHANGES, PATCH, READY, finding, grade, outcome, start

from gatekeeper_tools import ledger, registry
from gatekeeper_tools.model import RunState


async def amend(env, run, changes, finding_id="CODE-1", reason="the owner accepts it as ACME-12"):
	return await env.call("amend_finding", {"run": run, "finding_id": finding_id, "changes": changes, "reason": reason})


async def state(env, run):
	return (await env.call("run_status", {"run": run}))["data"]["state"]


async def test_accepting_a_graded_blocker_as_a_ticket_regrades_the_run(env, monkeypatch):
	run = await start(env, monkeypatch)
	env.github["files"] = {"acme/api#142": [{"path": "app/seats.py", "patch": PATCH}]}
	assert await outcome(env, run, finding()) == "graded"
	assert (await grade(env, run))["pair"]["reasons"] == ["CODE-1 unaddressed"]
	assert (await env.call("draft_review", {"run": run, **API}))["data"]["draft"] == "d1"

	out = await amend(env, run, {"accepted_ticket": "ACME-12"})
	assert out["ok"] and out["data"]["from_state"] == "drafted" and out["data"]["audit"] == 1, out
	assert await state(env, run) == "merged"
	stale = await env.call("draft_review", {"run": run, **API})
	assert stale["refusal"]["code"] == "bad_state", stale
	(row,) = ledger.amendments(registry.get(run))
	assert row.reason == "the owner accepts it as ACME-12" and row.from_state == "drafted"
	assert row.before.finding.accepted_ticket is None and row.after.finding.accepted_ticket == "ACME-12"

	keys = {"acme/api#142": "proven"}
	regraded = await env.call("verdict", {"run": run, "claim": keys})
	assert regraded["ok"] and regraded["data"]["pair"]["verdict"] == READY, regraded
	assert (await env.call("draft_review", {"run": run, **API}))["data"]["draft"] == "d2"


async def test_an_amendment_passes_the_gate_again_and_a_refused_one_changes_nothing(env, monkeypatch):
	run = await start(env, monkeypatch)
	assert await outcome(env, run, finding(severity={"code": "P2"})) == "graded"
	early = await amend(env, run, {"accepted_ticket": "ACME-12"})
	assert early["refusal"]["code"] == "bad_state", early
	assert (await grade(env, run))["pair"]["verdict"] == READY

	assert (await amend(env, run, {"proof": []}))["refusal"]["code"] == "bad_proof"
	assert (await amend(env, run, {"accepted_ticket": "ACME-12"}, reason=" "))["refusal"]["code"] == "bad_input"
	assert (await amend(env, run, {"id": "CODE-9"}))["refusal"]["code"] == "bad_input"
	assert (await amend(env, run, {"title": "x"}, finding_id="CODE-7"))["refusal"]["code"] == "not_found"
	assert await state(env, run) == "graded" and ledger.amendments(registry.get(run)) == []

	raised = await amend(env, run, {"severity": {"code": "P1"}}, reason="the repro shows a lost seat, not a wrong count")
	assert raised["ok"] and raised["data"]["outcome"] == "graded", raised
	assert (await grade_again(env, run))["pair"]["verdict"] == CHANGES

	ledger.save_post(registry.get(run), ledger.Post(pr="acme/api#142", draft="d1", payload_sha256="0" * 64, event="COMMENT",
		head_sha="a" * 40, review_id=1, url="https://example.test/r/1"))
	final = await amend(env, run, {"accepted_ticket": "ACME-12"})
	assert final["refusal"]["code"] == "bad_state" and "posted" in final["summary"], final


async def grade_again(env, run):
	assert registry.get(run).state == RunState.merged
	out = await env.call("verdict", {"run": run, "claim": {"acme/api#142": "proven"}})
	assert out["ok"], out
	return out["data"]
