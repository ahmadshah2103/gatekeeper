import hashlib
import json
import sqlite3

import pytest
from conftest import SHA, pr

from gatekeeper_tools import findings, registry
from gatekeeper_tools.model import RefusalCode, Refused, RunState

API = {"repo": "acme/api", "number": 142}
WEB = {"repo": "acme/web", "number": 77}
PATCH = "@@ -5,3 +8,7 @@ class Seats:\n ctx\n+a\n+b\n+c\n+d\n ctx\n-old\n ctx"  # new-side lines 8 to 14


async def start(env, monkeypatch, *prs):
	"""A run on `prs` (heads a, b, ...), moved straight to `helpers`, with a few proof files in its folder."""
	prs = prs or (API,)
	for p, head in zip(prs, "ab", strict=False):
		env.github["prs"][f"{p['repo']}#{p['number']}"] = pr(head)
	out = await env.call("run_create", {"workspace": "acme", "prs": list(prs)})
	run = out["data"]["run"]
	for key, value in env.vars.items():
		monkeypatch.setenv(key, value)
	for state in (RunState.prepped, RunState.built, RunState.healthy, RunState.helpers):
		registry.advance(run, state)
	folder = env.root / "runs" / run
	for name in ("code/repro.out", "ux/shot.png", "security/replay.out"):
		(folder / name).parent.mkdir(parents=True, exist_ok=True)
		(folder / name).write_text(name)
	return run


def finding(id="CODE-1", **over):
	base = {
		"id": id,
		"title": "Seat count drifts",
		"check": [f"C{id.split('-')[1]}{id.split('-')[0]}"],
		"owning_area": "code",
		"repo": "acme/api",
		"location": {"path": "app/seats.py", "line": 10, "end_line": 12, "on_diff": True},
		"severity": {"code": "P1"},
		"trigger": "an owner removes the same seat twice",
		"failure": "the seat count goes negative",
		"fix": "lock the seat row before the update",
		"missing_test": {"where": "tests/test_seats.py", "input": "remove one seat twice", "assert": "count is 0"},
		"verification": "verified_on_build",
		"proven_at": {"acme/api": SHA["a"]},
		"proof": [{"path": "code/repro.out"}],
	}
	return {**base, **over}


def at(path, line=None, end_line=None, on_diff=True):
	return {"path": path, "line": line, "end_line": end_line, "on_diff": on_diff}


def security(kind="vulnerability", certainty="traced", confidence=9, **over):
	return {"kind": kind, "certainty": certainty, "confidence": confidence, **over}


def sec(id="SEC-1", grade="P1", verification="read", **over):
	return finding(id, owning_area="security", severity={"code": grade}, verification=verification, proof=[{"path": "security/replay.out"}], **over)


async def record(env, run, f, **kw):
	return await env.call("record_finding", {"run": run, "finding": f, **kw})


async def outcome(env, run, f, **kw):
	out = await record(env, run, f, **kw)
	assert out["ok"], out
	return out["data"]["outcome"]


async def refusal(env, run, f, **kw):
	out = await record(env, run, f, **kw)
	assert out["ok"] is False, out
	return out["refusal"]["code"]


async def merge(env, run, areas=None):
	return await env.call("ledger_merge", {"run": run, "areas": areas or {"code": "ran"}})


def rows_by_id(out):
	assert out["ok"], out
	return {r["id"]: r for r in out["data"]["rows"]}


# §8.2, one test per row of the evidence gate.


async def test_verified_on_build_allows_any_grade(env, monkeypatch):
	run = await start(env, monkeypatch)
	assert await outcome(env, run, finding(severity={"code": "P0"})) == "graded"
	assert await outcome(env, run, finding("CODE-2", verification="tested", severity={"code": "P0"}, location=at("app/b.py", 3))) == "graded"
	assert rows_by_id(await merge(env, run))["CODE-1"]["grade"] == "P0"


async def test_read_caps_at_p1_and_a_p0_needs_a_repro_by_merge(env, monkeypatch):
	run = await start(env, monkeypatch)
	assert await outcome(env, run, finding("CODE-1", verification="read", severity={"code": "P0"})) == "needs_repro"
	assert await outcome(env, run, finding("CODE-2", verification="read", severity={"code": "P0"}, location=at("app/b.py", 3))) == "needs_repro"
	assert await outcome(env, run, finding("CODE-3", verification="read", location=at("app/c.py", 3))) == "graded"
	assert await refusal(env, run, finding("CODE-4", verification="read", location=at("app/d.py"))) == "bad_input"
	assert await outcome(env, run, finding("CODE-2", severity={"code": "P0"}, location=at("app/b.py", 3))) == "graded"
	out = await merge(env, run)
	rows = rows_by_id(out)
	assert rows["CODE-1"]["grade"] == "P1" and rows["CODE-1"]["labels"] == ["read, not reproduced"]
	assert rows["CODE-2"]["grade"] == "P0" and rows["CODE-3"]["grade"] == "P1"
	assert out["data"]["downgraded"] == [{"id": "CODE-1", "from": "P0", "to": "P1", "why": "read, not reproduced"}]


async def test_inferred_becomes_an_author_question(env, monkeypatch):
	run = await start(env, monkeypatch)
	assert await outcome(env, run, finding(verification="inferred", proof=[])) == "question"
	row = rows_by_id(await merge(env, run))["CODE-1"]
	assert row["kind"] == "question" and row["grade"] == ""


async def test_security_confirmed_reaches_p0_only_for_a_replayed_vulnerability(env, monkeypatch):
	run = await start(env, monkeypatch)
	confirmed = security(certainty="confirmed")
	assert await refusal(env, run, sec(grade="P0", verification="verified_on_build", security=confirmed)) == "over_cap"
	gap = security(kind="control_gap", certainty="confirmed", replay="confirm")
	assert await refusal(env, run, sec(grade="P0", verification="verified_on_build", security=gap)) == "over_cap"
	replayed = security(certainty="confirmed", replay="confirm")
	assert await outcome(env, run, sec(grade="P0", verification="verified_on_build", security=replayed)) == "graded"


async def test_security_traced_control_gap_is_p1_only_on_a_sensitive_path_or_removed_control(env, monkeypatch):
	run = await start(env, monkeypatch)
	for kind in ("control_gap", "insecure_default"):
		assert await refusal(env, run, sec(security=security(kind=kind, sensitive_tier=3))) == "over_cap"
		assert await outcome(env, run, sec(grade="P2", security=security(kind=kind))) == "graded"
	assert await outcome(env, run, sec(security=security(kind="control_gap", sensitive_tier=2))) == "graded"
	assert await outcome(env, run, sec(security=security(kind="control_gap", removed_control=True))) == "graded"


async def test_security_traced_design_flaw_is_p1_only_for_a_broken_invariant_or_trifecta(env, monkeypatch):
	run = await start(env, monkeypatch)
	assert await refusal(env, run, sec(security=security(kind="design_flaw"))) == "over_cap"
	assert await outcome(env, run, sec(security=security(kind="design_flaw", broken_invariant=True))) == "graded"
	assert await outcome(env, run, sec(security=security(kind="design_flaw", lethal_trifecta=True))) == "graded"


async def test_security_needs_validation_or_mid_confidence_becomes_a_question(env, monkeypatch):
	run = await start(env, monkeypatch)
	assert await outcome(env, run, sec(grade="P0", security=security(certainty="needs_validation"))) == "question"
	assert await outcome(env, run, sec("SEC-2", grade="P0", security=security(confidence=7))) == "question"
	assert await outcome(env, run, sec("SEC-3", grade="P0", security=security(confidence=5))) == "question"
	assert await refusal(env, run, sec("SEC-4", grade="P0", security=security(confidence=4))) == "bad_input"


async def test_a_read_p0_over_its_security_cap_is_over_cap_not_needs_repro(env, monkeypatch):
	run = await start(env, monkeypatch)
	assert await refusal(env, run, sec(grade="P0", security=security(kind="design_flaw"))) == "over_cap"
	replayed = security(certainty="confirmed", replay="confirm")
	assert await outcome(env, run, sec(grade="P0", security=replayed)) == "needs_repro"


async def test_a_sec_finding_takes_the_security_block_and_caps_in_any_area(env, monkeypatch):
	run = await start(env, monkeypatch)
	assert await refusal(env, run, finding("SEC-1", severity={"code": "P0"})) == "bad_input"
	confirmed = security(certainty="confirmed")
	assert await refusal(env, run, finding("SEC-1", severity={"code": "P0"}, security=confirmed)) == "over_cap"
	assert await outcome(env, run, finding("SEC-1", security=confirmed)) == "graded"
	assert rows_by_id(await merge(env, run))["SEC-1"]["area"] == "security"


async def test_tool_candidates_stay_ungraded_until_replayed(env, monkeypatch):
	run = await start(env, monkeypatch)
	ux = {"severity": {"ux": "U1"}, "owning_area": "ux", "proof": [{"path": "ux/shot.png"}]}
	assert await outcome(env, run, finding("BOMB-1", verification="read", location=at("web/a.tsx", 1), **ux)) == "candidate"
	assert await outcome(env, run, finding("TLA-1", verification="read", severity={"code": "P0"}, location=at("app/t.py", 1))) == "candidate"
	gate_1 = finding("GATE-1", verification="read", location=at("app/g.py", 1))
	assert await outcome(env, run, gate_1) == "candidate"
	assert await outcome(env, run, finding("SG-1", verification="tested", location=at("app/s.py", 1))) == "graded"
	out = await merge(env, run)
	assert out["ok"] is False and out["refusal"]["code"] == "ungraded", out
	assert "GATE-1" in out["refusal"]["reason"] and "BOMB-1" not in out["refusal"]["reason"]
	assert (await env.call("run_status", {"run": run}))["data"]["state"] == "helpers"
	assert await outcome(env, run, {**gate_1, "status": "dropped", "dropped_reason": "noise"}) == "dropped"
	rows = rows_by_id(await merge(env, run))
	assert (rows["BOMB-1"]["grade"], rows["BOMB-1"]["labels"]) == ("U2", ["not replayed"])
	assert (rows["TLA-1"]["grade"], rows["TLA-1"]["labels"]) == ("P1", ["read, not reproduced"])
	assert rows["SG-1"]["ungraded"] is False and "GATE-1" not in rows


async def test_candidates_pass_the_screenshot_and_exact_line_checks(env, monkeypatch):
	run = await start(env, monkeypatch)
	ux = {"severity": {"ux": "U1"}, "owning_area": "ux", "verification": "read"}
	assert await refusal(env, run, finding("BOMB-1", proof=[], location=at("web/a.tsx", 1), **ux)) == "ux_no_screenshot"
	assert await refusal(env, run, finding("BOMB-1", proof=[{"path": "ux/shot.png"}], location=at("web/a.tsx"), **ux)) == "bad_input"
	assert await refusal(env, run, finding("TLA-1", verification="read", location=at("app/t.py"))) == "bad_input"


# §8.2, the other refusals.


async def test_proven_at_must_be_a_full_sha_the_run_has_seen(env, monkeypatch):
	run = await start(env, monkeypatch)
	assert await refusal(env, run, finding(proven_at={"acme/api": SHA["a"][:12]})) == "bad_input"
	assert await refusal(env, run, finding(proven_at={})) == "bad_input"
	assert await refusal(env, run, finding(proven_at={"acme/api": SHA["f"]})) == "unseen_sha"
	assert await refusal(env, run, finding(proven_at={"acme/api": SHA["a"], "acme/web": SHA["a"]})) == "bad_input"


async def test_proof_on_an_older_head_is_stale_at_record_and_at_merge(env, monkeypatch):
	run = await start(env, monkeypatch)
	assert await outcome(env, run, finding()) == "graded"
	env.github["prs"]["acme/api#142"] = pr("c")
	env.github["compares"][f"acme/api:{SHA['a']}...{SHA['c']}"] = {"status": "ahead", "commits": [{"sha": SHA["c"], "parents": 1}], "files": []}
	assert (await env.call("head_check", {"run": run}))["ok"]
	assert await refusal(env, run, finding("CODE-2", location=at("app/b.py", 1))) == "stale_proof"
	assert await outcome(env, run, finding("CODE-2", location=at("app/b.py", 1), proven_at={"acme/api": SHA["c"]})) == "graded"
	out = await merge(env, run)
	assert out["refusal"]["code"] == "stale_proof" and "CODE-1" in out["refusal"]["reason"] and "CODE-2" not in out["refusal"]["reason"]


async def test_proof_must_exist_inside_the_run_folder_and_stay_unchanged(env, monkeypatch):
	run = await start(env, monkeypatch)
	(env.root / "outside.txt").write_text("x")
	assert await refusal(env, run, finding(proof=[{"path": "../outside.txt"}])) == "bad_proof"
	assert await refusal(env, run, finding(proof=[{"path": str(env.root / "outside.txt")}])) == "bad_proof"
	assert await refusal(env, run, finding(proof=[{"path": "code/missing.out"}])) == "bad_proof"
	assert await refusal(env, run, finding(proof=[])) == "bad_proof"
	assert await refusal(env, run, finding(proof=[{"path": "code/repro.out", "sha256": "0" * 64}])) == "bad_proof"
	out = await record(env, run, finding())
	digest = hashlib.sha256(b"code/repro.out").hexdigest()
	assert out["data"]["proofs"] == [{"path": "code/repro.out", "sha256": digest, "bytes": 14}]
	(env.root / "runs" / run / "code/repro.out").write_text("edited")
	assert (await merge(env, run))["refusal"]["code"] == "bad_proof"


async def test_ux_finding_needs_a_screenshot_at_the_head(env, monkeypatch):
	run = await start(env, monkeypatch)
	ux = {"owning_area": "ux", "severity": {"ux": "U2"}, "location": at("web/a.tsx", 4)}
	assert await refusal(env, run, finding("UX-1", **ux)) == "ux_no_screenshot"
	assert await outcome(env, run, finding("UX-1", proof=[{"path": "ux/shot.png"}], **ux)) == "graded"


async def test_taste_point_graded_blocking_is_refused_and_otherwise_becomes_a_question(env, monkeypatch):
	run = await start(env, monkeypatch)
	evidence = {"apps": [{"app": n, "link_or_path": f"ux/{n}.png", "how": "groups by team"} for n in "abc"], "rationale": "fits"}
	ux = {"owning_area": "ux", "taste": True, "proof": [{"path": "ux/shot.png"}], "location": at("web/a.tsx", 4)}
	assert await refusal(env, run, finding("UX-1", severity={"ux": "U2"}, ux_evidence=evidence, **ux)) == "taste_graded"
	assert await refusal(env, run, finding("UX-1", severity={"ux": "U3"}, **ux)) == "bad_input"
	assert await outcome(env, run, finding("UX-1", severity={"ux": "U3"}, ux_evidence=evidence, **ux)) == "question"


async def test_pitfall_finding_needs_a_diff_line(env, monkeypatch):
	run = await start(env, monkeypatch)
	assert await refusal(env, run, finding(check=["PF-DB-05"], location=at("app/seats.py", 10, on_diff=False))) == "pitfall_off_diff"
	assert await outcome(env, run, finding(check=["PF-DB-05"])) == "graded"


async def test_record_finding_needs_the_helpers_state(env):
	env.github["prs"]["acme/api#142"] = pr("a")
	run = (await env.call("run_create", {"workspace": "acme", "prs": [API]}))["data"]["run"]
	assert await refusal(env, run, finding()) == "bad_state"


async def healthy(env, monkeypatch):
	"""A run that has just passed health, before any helper recorded anything."""
	run = await start(env, monkeypatch)
	for state in (RunState.prepped, RunState.built, RunState.healthy):
		registry.advance(run, state)
	return run


async def test_a_healthy_run_moves_to_helpers_on_its_first_finding(env, monkeypatch):
	run = await healthy(env, monkeypatch)
	assert await refusal(env, run, finding(severity={"code": "P9"})) == "bad_input"
	assert (await env.call("run_status", {"run": run}))["data"]["state"] == "healthy"
	assert await outcome(env, run, finding()) == "graded"
	assert (await env.call("run_status", {"run": run}))["data"]["state"] == "helpers"


async def test_a_healthy_run_with_no_findings_merges(env, monkeypatch):
	run = await healthy(env, monkeypatch)
	assert (await merge(env, run))["ok"]
	assert (await env.call("run_status", {"run": run}))["data"]["state"] == "merged"


def test_unknown_check_is_refused_when_an_index_is_given():
	f = findings.Finding.model_validate(finding(check=["C99"]))
	profile = findings.load_profile("v2")
	assert findings.gate(f, profile) is findings.Outcome.graded
	with pytest.raises(Refused) as exc:
		findings.gate(f, profile, known_checks={"C28"})
	assert exc.value.refusal.code is RefusalCode.unknown_check


# §8.3 dedupe by root cause.


async def test_merge_groups_overlapping_lines_and_keeps_the_strongest(env, monkeypatch):
	run = await start(env, monkeypatch)
	await outcome(env, run, finding("CODE-1", severity={"code": "P2"}, location=at("app/seats.py", 10, 12)))
	shot = [{"path": "ux/shot.png"}]
	await outcome(env, run, finding("UX-1", owning_area="ux", severity={"ux": "U2"}, proof=shot, location=at("app/seats.py", 12, 14)))
	gap = security(kind="control_gap", sensitive_tier=1)
	await outcome(env, run, sec("SEC-1", security=gap, location=at("app/seats.py", 11)))
	await outcome(env, run, finding("CODE-2", location=at("app/seats.py", 40)))
	await outcome(env, run, finding("ARCH-1", owning_area="architecture", location=at("app/other.py", 1), same_root_as=["CODE-2"]))
	out = await merge(env, run)
	rows = rows_by_id(out)
	merged = next(r for r in rows.values() if "SEC-1" in r["members"])
	assert sorted(merged["members"]) == ["CODE-1", "SEC-1", "UX-1"]
	assert merged["grade"] == "P1 / U2" and merged["area"] == "security"
	linked = next(r for r in rows.values() if "ARCH-1" in r["members"])
	assert sorted(linked["members"]) == ["ARCH-1", "CODE-2"]
	assert len(rows) == 2


async def test_undecidable_match_comes_back_as_a_possible_duplicate(env, monkeypatch):
	run = await start(env, monkeypatch)
	await outcome(env, run, finding("CODE-1", check=["C28"]))
	await outcome(env, run, finding("CODE-2", check=["C30"], verification="tested", location=at("app/seats.py")))
	await outcome(env, run, finding("CODE-3", check=["C28"], location=at("app/billing.py", 5)))
	out = await merge(env, run)
	assert out["ok"] is False and out["refusal"]["code"] == "possible_duplicate"
	pairs = {(p["a"], p["b"]) for p in out["data"]["pairs"]}
	assert pairs == {("CODE-1", "CODE-2"), ("CODE-1", "CODE-3")}
	assert (await env.call("run_status", {"run": run}))["data"]["state"] == "helpers"
	await outcome(env, run, finding("CODE-2", check=["C30"], verification="tested", location=at("app/seats.py"), distinct_from=["CODE-1"]))
	await outcome(env, run, finding("CODE-3", check=["C28"], location=at("app/billing.py", 5), same_root_as=["CODE-1"]))
	rows = rows_by_id(await merge(env, run))
	assert sorted(map(sorted, (r["members"] for r in rows.values()))) == [["CODE-1", "CODE-3"], ["CODE-2"]]
	assert (await env.call("run_status", {"run": run}))["data"]["state"] == "merged"


async def test_merge_waits_for_required_areas(env, monkeypatch):
	run = await start(env, monkeypatch)
	out = await merge(env, run, {"code": "ran", "ux": "pending"})
	assert out["ok"] is False and out["refusal"]["code"] == "areas_pending"


# §8.5 merge verdict, per profile.

CHANGES = "Changes needed (do not merge)"
READY = "Ready to merge"


async def grade(env, run, claim="proven", trivial=False, areas=None):
	"""Merge, then grade every PR of the run with the same claim and trivial flag."""
	assert (await merge(env, run, areas))["ok"]
	keys = [f"{p['repo']}#{p['number']}" for p in (await env.call("run_status", {"run": run}))["data"]["prs"]]
	out = await env.call("verdict", {"run": run, "claim": dict.fromkeys(keys, claim), "trivial": dict.fromkeys(keys, trivial)})
	assert out["ok"], out
	return out["data"]


V2_CASES = {
	"open P1 blocks": ([finding(severity={"code": "P1"})], {}, CHANGES, "CODE-1 unaddressed"),
	"P1 with a ticket passes": ([finding(accepted_ticket="ACME-12")], {}, READY, None),
	"fixed P1 passes": ([finding(status="fixed")], {}, READY, None),
	"open P2 passes": ([finding(severity={"code": "P2"})], {}, READY, None),
	"core-purpose P2 blocks": ([finding(severity={"code": "P2"}, core_purpose=True)], {}, CHANGES, "CODE-1 unaddressed"),
	"P0 with a ticket still blocks": ([finding(severity={"code": "P0"}, accepted_ticket="ACME-12")], {}, CHANGES, "open P0/U1: CODE-1"),
	"unproven claim blocks": ([], {"claim": "unproven"}, CHANGES, "core claim unproven: acme/api#142"),
	"trivial PR skips the claim": ([], {"claim": "unproven", "trivial": True}, READY, None),
	"area not reviewed blocks": ([], {"areas": {"code": "ran", "ux": "not_reviewed"}}, CHANGES, "required area not reviewed: ux"),
}


@pytest.mark.parametrize("case", V2_CASES, ids=list(V2_CASES))
async def test_verdict_v2(env, monkeypatch, case):
	recorded, kw, expected, reason = V2_CASES[case]
	run = await start(env, monkeypatch)
	for f in recorded:
		await outcome(env, run, f)
	data = await grade(env, run, **kw)
	pair = data["pair"]
	assert pair["verdict"] == expected and data["prs"]["acme/api#142"] == pair
	assert reason is None and pair["reasons"] == [] or reason in pair["reasons"]
	assert (await env.call("run_status", {"run": run}))["data"]["state"] == "graded"


async def test_verdict_v1_needs_issue_types_and_lets_p4_pass_unposted(env, monkeypatch):
	run = await start(env, monkeypatch)
	env.github["files"] = {"acme/api#142": [{"path": "app/seats.py", "patch": PATCH}]}
	assert await refusal(env, run, finding(severity={"code": "P4"}), profile="v1") == "bad_input"
	assert await outcome(env, run, finding(severity={"code": "P4"}, issue_type="maintainability"), profile="v1") == "graded"
	assert await refusal(env, run, finding("CODE-2", issue_type="bug", location=at("app/b.py", 1)), profile="v2") == "bad_input"
	assert (await grade(env, run))["pair"]["verdict"] == READY
	out = await env.call("draft_review", {"run": run, **API})
	assert out["ok"], out
	assert out["data"]["comments"] == [] and "Seat count drifts" not in out["data"]["body"]


async def test_record_finding_defaults_to_the_profile_the_ledger_is_on(env, monkeypatch):
	run = await start(env, monkeypatch)
	assert await outcome(env, run, finding(issue_type="bug"), profile="v1") == "graded"
	assert await outcome(env, run, finding("CODE-2", issue_type="bug", location=at("app/b.py", 3))) == "graded"


async def test_verdict_v1_blocks_on_the_same_labels(env, monkeypatch):
	run = await start(env, monkeypatch)
	await outcome(env, run, finding(severity={"code": "P1"}, issue_type="bug"), profile="v1")
	assert (await grade(env, run))["pair"]["verdict"] == CHANGES


async def test_verdict_per_pr_and_pair_notes_a_pr_ready_only_with_its_pair(env, monkeypatch):
	run = await start(env, monkeypatch, API, WEB)
	both = {"acme/api": SHA["a"], "acme/web": SHA["b"]}
	await outcome(env, run, finding(proven_at=both))
	data = await grade(env, run)
	assert data["prs"]["acme/api#142"]["verdict"] == CHANGES
	assert data["prs"]["acme/web#77"]["verdict"] == READY
	assert data["prs"]["acme/web#77"]["notes"] == ["Ready only together with acme/api#142, which still has blockers."]
	assert data["pair"]["verdict"] == CHANGES


async def test_claim_is_per_pr_and_a_missing_pr_is_unproven(env, monkeypatch):
	run = await start(env, monkeypatch, API, WEB)
	assert (await merge(env, run))["ok"]
	out = await env.call("verdict", {"run": run, "claim": {"acme/nope#1": "proven"}})
	assert out["ok"] is False and out["refusal"]["code"] == "bad_input", out
	out = await env.call("verdict", {"run": run, "claim": {"acme/api#142": "proven"}})
	assert out["ok"], out
	prs = out["data"]["prs"]
	assert prs["acme/api#142"]["verdict"] == READY and prs["acme/web#77"]["reasons"] == ["core claim unproven: acme/web#77"]
	assert out["data"]["pair"]["reasons"] == ["core claim unproven: acme/web#77"]


async def test_trivial_is_per_pr(env, monkeypatch):
	run = await start(env, monkeypatch, API, WEB)
	assert (await merge(env, run))["ok"]
	out = await env.call("verdict", {"run": run, "claim": {"acme/api#142": "unproven"}, "trivial": {"acme/web#77": True}})
	assert out["ok"], out
	prs = out["data"]["prs"]
	assert prs["acme/web#77"]["verdict"] == READY and prs["acme/api#142"]["reasons"] == ["core claim unproven: acme/api#142"]
	assert out["data"]["pair"]["reasons"] == ["core claim unproven: acme/api#142"]


async def test_a_root_shared_across_repos_blocks_and_drafts_in_both_prs(env, monkeypatch):
	run = await start(env, monkeypatch, API, WEB)
	env.github["files"] = {"acme/api#142": [{"path": "app/seats.py", "patch": PATCH}], "acme/web#77": [{"path": "web/a.tsx", "patch": PATCH}]}
	await outcome(env, run, finding("CODE-1"))
	ux = {"owning_area": "ux", "repo": "acme/web", "severity": {"ux": "U2"}, "proof": [{"path": "ux/shot.png"}], "proven_at": {"acme/web": SHA["b"]}}
	await outcome(env, run, finding("UX-1", location=at("web/a.tsx", 9), same_root_as=["CODE-1"], **ux))
	data = await grade(env, run)
	assert data["prs"]["acme/api#142"]["reasons"] == data["prs"]["acme/web#77"]["reasons"] == ["CODE-1 unaddressed"]
	web = (await env.call("draft_review", {"run": run, **WEB}))["data"]
	assert web["comments"] == [] and "Seat count drifts" in web["body"]
	assert web["moved_to_body"] == [{"id": "CODE-1", "path": "app/seats.py", "line": 10, "why": "in acme/api, not this PR"}]
	api = (await env.call("draft_review", {"run": run, **API}))["data"]
	assert [c["path"] for c in api["comments"]] == ["app/seats.py"] and api["moved_to_body"] == []


# Drafts.


async def test_draft_puts_diff_lines_inline_and_moves_the_rest_into_the_body(env, monkeypatch):
	run = await start(env, monkeypatch, API, WEB)
	env.github["files"] = {"acme/api#142": [{"path": "app/seats.py", "patch": PATCH}, {"path": "app/logo.png"}]}
	await outcome(env, run, finding("CODE-1", check=["C28"], location=at("app/seats.py", 10, 12)))
	await outcome(env, run, finding("CODE-2", check=["C30"], title="Refund skips audit", location=at("app/seats.py", 30)))
	await outcome(env, run, finding("CODE-3", check=["C31"], severity={"code": "P3"}, title="Magic string", location=at("app/a.py", 2, on_diff=False)))
	await grade(env, run)
	out = await env.call("draft_review", {"run": run, **API})
	assert out["ok"], out
	data = out["data"]
	assert [(c["path"], c.get("start_line"), c["line"], c["side"]) for c in data["comments"]] == [("app/seats.py", 10, 12, "RIGHT")]
	assert {(m["id"], m["why"]) for m in data["moved_to_body"]} == {("CODE-2", "line is not on the diff"), ("CODE-3", "marked off the diff")}
	body, mark = data["body"].rsplit("\n\n", 1)
	assert "**Verdict:** Changes needed (do not merge)" in body
	assert "Refund skips audit" in body and "**Missing test:** in `tests/test_seats.py`" in body
	assert "<details><summary>Minor (1)</summary>" in body and "Paired review: `acme/web#77`." in body
	assert "CODE-" not in body and "C28" not in body
	with sqlite3.connect(env.root / "runs" / run / "ledger.sqlite") as db:
		stored, digest = db.execute("SELECT payload, payload_sha256 FROM drafts WHERE pr = 'acme/api#142'").fetchone()
	assert hashlib.sha256(stored.encode()).hexdigest() == digest == data["payload_sha256"]
	assert json.loads(stored) == {"commit_id": SHA["a"], "body": body, "comments": data["comments"]}
	assert mark == f"<!-- gatekeeper:run={run} draft={data['draft']} sha={digest} -->"
	assert data["suggested_event"] == "REQUEST_CHANGES"
	web = await env.call("draft_review", {"run": run, **WEB})
	assert web["ok"] and web["data"]["draft"] != data["draft"] and web["data"]["suggested_event"] == "APPROVE"
	assert (await env.call("run_status", {"run": run}))["data"]["state"] == "drafted"


async def test_draft_refuses_when_the_head_moved_since_grading(env, monkeypatch):
	run = await start(env, monkeypatch)
	await grade(env, run)
	env.github["prs"]["acme/api#142"] = pr("c")
	env.github["compares"][f"acme/api:{SHA['a']}...{SHA['c']}"] = {"status": "ahead", "commits": [{"sha": SHA["c"], "parents": 1}], "files": []}
	out = await env.call("draft_review", {"run": run, **API})
	assert out["ok"] is False and out["refusal"]["code"] == "head_moved"
	assert (await env.call("run_status", {"run": run}))["data"]["state"] == "graded"
