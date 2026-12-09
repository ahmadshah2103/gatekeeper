"""The corpus: manifest checks, scoring as a pure function, and one replay through the tools against local git remotes."""

import json
import shutil
import sys

import pytest
import yaml
from conftest import EXAMPLES
from test_build import Remote

from gatekeeper_tools import corpus, registry
from gatekeeper_tools.findings import Grade, Location, MissingTest, load_profile
from gatekeeper_tools.ledger import LedgerRow
from gatekeeper_tools.model import Refused, RunState
from gatekeeper_tools.verdict import CHANGES, READY

V2 = load_profile("v2")
API, WEB = "kestrel-labs/kestrel-api", "kestrel-labs/kestrel-web"
SAMPLE = EXAMPLES.parent / "corpus" / "kestrel.example.yml"


def row(id, repo=API, checks=("GATE01",), code="P1", ux=None, verification="tested", proofs=1, kind="finding", path="app/routes/reports.py"):
	return LedgerRow(
		id=id, members=[id], kind=kind, status="open", grade=Grade(code=code, ux=ux) if code or ux else None, ungraded=False,
		labels=[], repo=repo, repos=[repo], location=Location(path=path, line=3, on_diff=True), owning_area="code",
		verification=verification, checks=list(checks), title="t", trigger="t", failure="f", fix="x",
		missing_test=MissingTest(where="w", input="i", **{"assert": "a"}), standard=None, core_purpose=False, accepted_ticket=None,
		asks_adr=False, proofs=[{"path": f"p{i}.out", "sha256": "0" * 64, "bytes": 1} for i in range(proofs)], private_notes=[],
	)  # fmt: skip


def case(**extra) -> corpus.Case:
	prs = [
		{"repo": API, "number": 41, "base_sha": "1" * 40, "head_sha": "2" * 40, "base_ref": "develop", "verdict": "changes"},
		{"repo": WEB, "number": 57, "base_sha": "3" * 40, "head_sha": "4" * 40, "base_ref": "develop", "verdict": "ready"},
	]
	must = [{"name": "open route", "repo": API, "checks": ["GATE01", "SEC05"], "severity": "P1"}]
	traps = [{"name": "invented P0", "max_severity": "P1"}, {"name": "web above U2", "repo": WEB, "max_severity": "U2"}]
	return corpus.Case.model_validate({"id": "c1", "prs": prs, "must_find": must, "must_not": traps} | extra)


def grading(api=CHANGES, web=READY) -> dict:
	return {"prs": {f"{API}#41": {"verdict": api}, f"{WEB}#57": {"verdict": web}}}


def score(rows, given=None, minutes=1.0, c=None):
	return corpus.score_run(c or case(), rows, grading() if given is None else given, V2, minutes, "kestrel-api41-web57-r1")


# Scoring a run


def test_a_matching_row_at_or_above_the_severity_is_found():
	s = score([row("CODE-3", checks=("PF-X", "SEC05"), code="P0", verification="tested")])
	assert s.found == {"open route": "CODE-3"} and s.missed == [] and s.recall == 1.0 and s.verdict_ok


def test_a_row_below_the_severity_or_elsewhere_is_missed():
	rows = [row("CODE-1", code="P2"), row("CODE-2", repo=WEB), row("CODE-3", checks=("OTHER",)), row("CODE-4", kind="question")]
	s = score(rows)
	assert s.found == {} and s.missed == ["open route"] and s.recall == 0.0
	assert s.extra == ["CODE-1", "CODE-2", "CODE-3"]


def test_severity_compares_on_its_own_axis():
	assert score([row("UX-1", code=None, ux="U1")]).missed == ["open route"]


def test_a_trap_is_hit_only_above_its_bar():
	assert score([row("CODE-1", code="P1"), row("UX-1", repo=WEB, code=None, ux="U2")]).traps == {}
	s = score([row("CODE-1", code="P0"), row("UX-1", repo=WEB, code=None, ux="U1")])
	assert s.traps == {"invented P0": ["CODE-1"], "web above U2": ["UX-1"]}


def test_a_trap_with_no_bar_is_hit_by_any_matching_finding():
	c = case(must_not=[{"name": "flags generated code", "path": "gen/*"}])
	assert score([row("CODE-1", path="gen/client.ts", code="P3")], c=c).traps == {"flags generated code": ["CODE-1"]}


def test_a_hard_block_grade_needs_build_or_test_proof():
	assert score([row("CODE-1", code="P0", verification="tested")]).unproven_hard == []
	assert score([row("CODE-1", code="P0", verification="read")]).unproven_hard == ["CODE-1"]
	assert score([row("CODE-1", code="P0", proofs=0)]).unproven_hard == ["CODE-1"]


def test_verdicts_must_all_match_and_a_missing_grading_matches_none():
	assert not score([], given=grading(api=READY)).verdict_ok
	missing = score([], given={})
	assert not missing.verdict_ok and missing.verdicts == {f"{API}#41": None, f"{WEB}#57": None}


# The pass bar across runs


def runs(*found: bool, minutes=1.0, **update):
	scores = [score([row("CODE-1")] if hit else [], minutes=minutes).model_copy(update={"run": f"r{i}"}) for i, hit in enumerate(found, 1)]
	return [s.model_copy(update=update) if i == 0 else s for i, s in enumerate(scores)]


def test_two_of_three_runs_pass_and_one_does_not():
	passed = corpus.score_case(case(), runs(True, False, True), must_find_in=2, time_factor=1.5)
	assert passed.passed and passed.found_in == {"open route": 2} and passed.verdict_in == 3
	failed = corpus.score_case(case(), runs(True, False, False), must_find_in=2, time_factor=1.5)
	assert not failed.passed and failed.reasons == ["must-find 'open route' found in 1 of 3 runs"]


def test_a_false_alarm_in_any_one_run_fails_the_case():
	out = corpus.score_case(case(), runs(True, True, True, traps={"invented P0": ["CODE-9"]}), must_find_in=2, time_factor=1.5)
	assert out.reasons == ["r1: trap 'invented P0' hit by CODE-9"]
	out = corpus.score_case(case(), runs(True, True, True, unproven_hard=["CODE-9"]), must_find_in=2, time_factor=1.5)
	assert out.reasons == ["r1: hard-block grade without build or test proof: CODE-9"]


def test_runs_must_keep_within_the_time_bar():
	slow = corpus.score_case(case(minutes=10), runs(True, True, True, minutes=16), must_find_in=2, time_factor=1.5)
	assert slow.reasons == ["within 15 minutes in 0 of 3 runs"]
	assert corpus.score_case(case(minutes=10), runs(True, True, True, minutes=14), must_find_in=2, time_factor=1.5).passed


# The manifest


def test_the_sample_manifest_parses():
	m = corpus.load(SAMPLE)
	assert (m.workspace, m.runs, m.must_find_in) == ("kestrel", 3, 2)
	assert [pr.key for pr in m.cases[0].prs] == [f"{API}#41", f"{WEB}#57"]


@pytest.mark.parametrize(
	("change", "message"),
	[
		(lambda m: m["cases"][0]["must_find"][0].update(severity="P9"), "not labels of profile v2"),
		(lambda m: m.update(must_find_in=4), "more than runs"),
		(lambda m: m["cases"][0]["must_find"][0].pop("checks"), "needs checks or a path"),
		(lambda m: m["cases"].append(m["cases"][0]), "case ids must be unique"),
		(lambda m: m["cases"][0]["prs"][0].update(head_sha="abc"), "head_sha"),
	],
)
def test_a_bad_manifest_is_refused(tmp_path, change, message):
	data = yaml.safe_load(SAMPLE.read_text())
	change(data)
	path = tmp_path / "m.yml"
	path.write_text(yaml.safe_dump(data))
	with pytest.raises(Refused, match=message):
		corpus.load(path)


# One replay through the tools


REVIEWER = """import json, sys
from gatekeeper_tools import registry
from gatekeeper_tools.model import RunState
from gatekeeper_tools.tools_ledger import ledger_merge, record_finding, verdict
from gatekeeper_tools.verdict import AreaStatus, ClaimStatus

run_id, plan = sys.argv[1], json.load(open(sys.argv[2]))
for state in ("prepped", "built", "healthy", "helpers"):  # stands in for prep, build_up and the health checks
	registry.advance(run_id, RunState(state))
for finding in plan.get(run_id.rsplit("-r", 1)[1], []):
	assert record_finding(run_id, finding).ok
assert ledger_merge(run_id, {"code": AreaStatus.ran}).ok
assert verdict(run_id, {f"{p.repo}#{p.number}": ClaimStatus.proven for p in registry.get(run_id).prs}).ok
"""


@pytest.fixture
def replay(tmp_path, monkeypatch):
	config = tmp_path / "config"
	shutil.copytree(EXAMPLES / "kestrel", config)
	remotes = tmp_path / "remotes" / "{slug}"
	for key, value in {
		"GATEKEEPER_HOME": tmp_path / "home", "GATEKEEPER_RUNS": tmp_path / "runs", "GATEKEEPER_CONFIG": config,
		"GATEKEEPER_GIT_REMOTE": remotes, "GATEKEEPER_MAX_RUNS": 1,
	}.items():  # fmt: skip
		monkeypatch.setenv(key, str(value))
	monkeypatch.delenv("GATEKEEPER_GITHUB_FIXTURE", raising=False)
	api, web = Remote(tmp_path, API, 41), Remote(tmp_path, WEB, 57)
	(tmp_path / "reviewer.py").write_text(REVIEWER)
	return tmp_path, api, web, remotes


def test_a_manifest_replays_through_the_tools_and_writes_a_score(replay):
	root, api, web, remotes = replay
	finding = {
		"id": "CODE-1", "title": "free tenant reaches the export", "check": ["GATE01"], "owning_area": "code", "repo": API,
		"location": {"path": "app/routes/reports.py", "line": 3, "on_diff": True}, "severity": {"code": "P1"},
		"trigger": "free owner calls export", "failure": "200, not 402", "fix": "add require_plan",
		"missing_test": {"where": "tests/test_reports.py", "input": "free owner", "assert": "402"},
		"verification": "read", "proven_at": {API: api.head},
	}  # fmt: skip
	(root / "plan.json").write_text(json.dumps({"1": [finding], "2": [finding], "3": []}))
	prs = [
		{"repo": API, "number": 41, "base_sha": api.base, "head_sha": api.head, "base_ref": "base-branch", "verdict": "changes"},
		{"repo": WEB, "number": 57, "base_sha": web.base, "head_sha": web.head, "base_ref": "base-branch", "verdict": "ready"},
	]
	manifest = {
		"version": 1, "workspace": "kestrel", "git_remote": str(remotes),
		"reviewer": [sys.executable, str(root / "reviewer.py"), "{run}", str(root / "plan.json")],
		"cases": [{"id": "open-route", "prs": prs, "minutes": 60,
			"must_find": [{"name": "open route", "repo": API, "checks": ["GATE01"], "severity": "P1"}],
			"must_not": [{"name": "invented P0", "max_severity": "P1"}]}],
	}  # fmt: skip
	(root / "m.yml").write_text(yaml.safe_dump(manifest))
	assert corpus.main(["run", str(root / "m.yml"), "--out", str(root / "score.json")]) == 0
	out = json.loads((root / "score.json").read_text())
	assert out["passed"]
	(c,) = out["cases"]
	assert c["found_in"] == {"open route": 2} and c["verdict_in"] == 2 and c["reasons"] == []
	assert [r["recall"] for r in c["runs"]] == [1.0, 1.0, 0.0]
	assert c["runs"][2]["verdicts"] == {f"{API}#41": READY, f"{WEB}#57": READY}
	assert [r.state for r in registry.all_runs()] == [RunState.torn_down] * 3
	assert not (root / "runs" / "corpus" / "open-route.github.posts.json").exists()


def test_a_failed_review_fails_its_case_and_its_run_is_still_torn_down(replay):
	root, api, web, remotes = replay
	manifest = yaml.safe_load(SAMPLE.read_text()) | {"git_remote": str(remotes), "reviewer": ["false"], "runs": 1, "must_find_in": 1}
	for pr, remote in zip(manifest["cases"][0]["prs"], (api, web), strict=True):
		pr |= {"base_ref": "base-branch", "base_sha": remote.base, "head_sha": remote.head}
	(root / "m.yml").write_text(yaml.safe_dump(manifest))
	(c,) = corpus.run(corpus.load(root / "m.yml"), root / "work")["cases"]
	assert not c["passed"] and c["reasons"][-1].endswith(": reviewer exited 1")
	assert [r.state for r in registry.all_runs()] == [RunState.torn_down]


def test_a_commit_missing_from_the_remote_stops_before_any_review(replay):
	root, api, _, remotes = replay
	manifest = yaml.safe_load(SAMPLE.read_text()) | {"git_remote": str(remotes), "reviewer": ["false"]}
	manifest["cases"][0]["prs"][0] |= {"base_ref": "base-branch", "base_sha": api.base}
	(root / "m.yml").write_text(yaml.safe_dump(manifest))
	with pytest.raises(Refused, match=f"{API} has no commit {'2' * 40}"):
		corpus.run(corpus.load(root / "m.yml"), root / "work")
	assert registry.all_runs() == []
