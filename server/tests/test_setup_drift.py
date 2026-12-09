"""Drift and learning: a repo that changed after setup is caught field by field and updated only with the person, and
what past reviews teach is saved only once the person approves it, then expires."""

import hashlib
import json
from datetime import timedelta
from pathlib import Path

import mcp.types as t
import pytest
import test_setup_propose
import yaml
from conftest import SHA
from mcp.client.client import Client
from test_ledger import finding
from test_setup_propose import SLUG, WS, Person, loaded, propose, until_done

from gatekeeper_tools import learn, ledger, registry
from gatekeeper_tools.findings import Finding, Outcome
from gatekeeper_tools.model import PrState, RunState
from gatekeeper_tools.server import mcp

MIGRATE = "uv run alembic upgrade head"
repo = test_setup_propose.repo  # the fixture: a git checkout of fastapi_app and an isolated gatekeeper home


async def call(tool: str, args: dict, person=None) -> dict:
	options = {"elicitation_callback": person} if person else {}
	async with Client(mcp, **options) as client:
		result = await client.call_tool(tool, {"workspace": WS, "repo": SLUG, **args} if tool != "record_finding" else args)
	return result.structured_content or json.loads(result.content[0].text)


def plant(root: Path) -> None:
	"""The repo moves on: the migrate command changes and a new CI job runs tests."""
	ci = root / ".github" / "workflows" / "ci.yml"
	text = ci.read_text().replace(f"{MIGRATE}\n", f"{MIGRATE}s\n")
	ci.write_text(text + "  integration:\n    runs-on: ubuntu-latest\n    steps:\n      - run: uv run pytest tests/integration\n")


def snapshot(root: Path) -> dict[str, str]:
	return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob("*")) if p.is_file()}


async def test_a_planted_drift_is_caught_field_by_field_and_the_check_writes_nothing(repo, tmp_path):
	await until_done(repo, Person())
	out = await call("setup_drift", {})
	assert out["ok"] and out["data"]["changes"] == [] and out["data"]["baseline"], out

	plant(repo)
	before = snapshot(tmp_path)
	out = await call("setup_drift", {})
	assert snapshot(tmp_path) == before
	changes = {c["field"]: c for c in out["data"]["changes"]}
	assert set(changes) == {"apps.backend.db.migrate", "ci.trust_checks"}, out
	migrate = changes["apps.backend.db.migrate"]
	assert (migrate["kind"], migrate["was"], migrate["now"], migrate["level"]) == ("changed", MIGRATE, f"{MIGRATE}s", "warn")
	assert migrate["evidence"] == [f".github/workflows/ci.yml:18 {MIGRATE}s"]
	checks = changes["ci.trust_checks"]
	assert checks["was"] == ["test (3.12)", "test (3.13)"] and checks["now"] == ["integration", "test (3.12)", "test (3.13)"]
	assert out["data"]["level"] == "warn"


async def test_a_framework_change_blocks(repo):
	await until_done(repo, Person())
	pyproject = repo / "pyproject.toml"
	pyproject.write_text(pyproject.read_text().replace("fastapi", "litestar"))
	out = await call("setup_drift", {})
	frameworks = next(c for c in out["data"]["changes"] if c["field"] == "apps.backend.frameworks")
	assert frameworks["level"] == "block" and out["data"]["level"] == "block"


async def test_update_asks_only_about_the_drift_and_patches_the_profile_once_confirmed(repo):
	await until_done(repo, Person())
	plant(repo)
	config_file = repo / ".gatekeeper" / "config.yml"
	written = config_file.read_text()

	out = await propose(repo, Person(approve=False), update=True)
	assert out["refusal"]["code"] == "not_confirmed"
	assert config_file.read_text() == written

	person = Person()
	out = await propose(repo, person, update=True)
	assert out["ok"] and out["data"]["next"] == "done", out
	[screen] = person.shown
	assert f"apps.backend.db.migrate = {MIGRATE}s  [found]" in screen and f"Was: {MIGRATE}" in screen
	assert "ci.trust_checks" in screen and "apps.backend.auth.kind" not in screen
	assert sorted(out["data"]["updated"]) == ["apps.backend.db.migrate", "ci.trust_checks"]

	profile = loaded()
	assert profile.config.apps["backend"].db.migrate == f"{MIGRATE}s"
	assert profile.config.ci.trust_checks == ["integration", "test (3.12)", "test (3.13)"]
	assert profile.config.apps["backend"].actors.free_actor == "free-owner"  # earlier answers stay
	assert profile.status("apps.backend.db.migrate") == "confirmed"
	assert (await call("setup_drift", {}))["data"]["changes"] == []

	again = snapshot(repo / ".gatekeeper")
	out = await propose(repo, Person(), update=True)
	assert out["ok"] and out["data"]["updated"] == [] and snapshot(repo / ".gatekeeper") == again


async def test_without_elicitation_the_update_screen_is_relayed(repo):
	await until_done(repo, Person())
	plant(repo)
	out = await propose(repo, update=True)
	assert out["data"]["next"] == "screen" and f"Was: {MIGRATE}" in out["data"]["screen"]
	out = await propose(repo, update=True, approve_screen=True)
	assert out["data"]["next"] == "done", out
	assert loaded().config.apps["backend"].db.migrate == f"{MIGRATE}s"


# Learning


class Decider:
	"""Answers the learning form with one decision, or declines it."""

	def __init__(self, decision="approve", action="accept"):
		self.decision, self.action, self.shown = decision, action, []

	async def __call__(self, context, params):
		self.shown.append(params.message)
		if self.action != "accept":
			return t.ElicitResult(action=self.action)
		props = params.requested_schema["properties"]
		return t.ElicitResult(action="accept", content={"proposal": props["proposal"]["default"], "decision": self.decision})


@pytest.fixture
async def learned(repo, monkeypatch):
	"""A set-up repo whose past reviews dropped the same Semgrep check in two PRs, and a live run to record into."""
	monkeypatch.setenv("GATEKEEPER_MAX_RUNS", "5")
	await until_done(repo, Person())
	for number in (1, 2):
		run = review(number)
		noise = sg(status="dropped", dropped_reason="string concat into a constant, not a query")
		ledger.record(run, "v2", noise, Outcome.dropped, [])
		registry.advance(run.id, RunState.torn_down)
	live = review(3)
	for state in (RunState.prepped, RunState.built, RunState.healthy, RunState.helpers):
		registry.advance(live.id, state)
	return live


def review(number: int):
	pr = PrState(repo=SLUG, number=number, head_sha=SHA["a"], base_sha=SHA["0"], head_ref="f", base_ref="main", author="dev")
	return registry.create(WS, f"api-{number}", [pr])


def sg(id="SG-1", path="app/reports.py", **over) -> Finding:
	raw = finding(id, check=["sql-concat"], repo=SLUG, location={"path": path, "line": 4, "on_diff": True}, verification="read", proof=[])
	return Finding.model_validate({**raw, "proven_at": {SLUG: SHA["a"]}, **over})


async def record(live, f: Finding) -> dict:
	out = await call("record_finding", {"run": live.id, "finding": f.model_dump(by_alias=True, exclude_none=True)})
	assert out["ok"], out
	return out


async def test_a_learned_suppression_is_not_applied_until_the_person_approves_it(learned, repo):
	out = await call("setup_learn", {})
	proposal = out["data"]["proposal"]
	assert out["data"]["next"] == "decide" and proposal["kind"] == "suppression"
	assert proposal["key"] == {"tool": "SG", "check": "sql-concat", "path": "app/reports.py"}
	assert "acme/api#1, acme/api#2" in proposal["text"] and len(proposal["evidence"]) == 2
	assert (await record(learned, sg()))["data"]["outcome"] == "candidate"

	declines = Decider(action="decline")
	assert (await call("setup_learn", {}, declines))["refusal"]["code"] == "declined"
	assert proposal["id"] in declines.shown[0]
	assert (await call("setup_learn", {"proposal": proposal["id"], "decision": "approve"}, Decider()))["refusal"]["code"] == "bad_input"
	assert not (repo / ".gatekeeper" / "learned").exists()
	assert (await record(learned, sg("SG-2")))["data"]["outcome"] == "candidate"


async def test_an_approved_suppression_applies_until_it_expires_and_not_after(learned, repo, monkeypatch):
	out = await call("setup_learn", {}, Decider())
	assert out["ok"] and out["data"]["decision"] == "approve", out
	saved = yaml.safe_load((repo / ".gatekeeper" / "learned" / "suppressions.yml").read_text())["suppressions"]
	assert [s["id"] for s in saved] == ["S-1"] and saved[0]["via"] == "elicitation"
	expires = learn.today() + timedelta(days=learn.DAYS)
	assert saved[0]["expires"] == expires.isoformat()
	assert (await call("setup_learn", {}))["data"]["pending"] == 0

	out = await record(learned, sg())
	assert out["data"]["outcome"] == "dropped" and f"suppressed by S-1 until {expires}" in out["summary"]
	assert (await record(learned, sg("SG-2", path="app/other.py")))["data"]["outcome"] == "candidate"
	assert (await record(learned, sg("SG-3", severity={"code": "P0"})))["data"]["outcome"] == "candidate"  # never a hard block

	monkeypatch.setattr(learn, "today", lambda: expires)
	assert (await record(learned, sg("SG-4")))["data"]["outcome"] == "dropped"
	monkeypatch.setattr(learn, "today", lambda: expires + timedelta(days=1))
	assert (await record(learned, sg("SG-5")))["data"]["outcome"] == "candidate"
	assert [r.finding.id for r in ledger.recorded(learned) if r.outcome is Outcome.dropped] == ["SG-1", "SG-4"]


async def test_one_pr_cannot_teach_a_suppression_and_a_rejection_is_not_asked_again(learned, repo):
	assert len((await call("setup_learn", {}))["data"]["proposal"]["evidence"]) == 2
	out = await call("setup_learn", {}, Decider("reject"))
	assert out["data"]["decision"] == "reject"
	assert (await call("setup_learn", {}))["data"]["pending"] == 0
	assert not (repo / ".gatekeeper" / "learned").exists()


async def test_a_gate_class_no_route_carries_is_proposed_and_removed_only_on_approval(learned, repo):
	for run in registry.all_runs():
		if run.id != learned.id:
			listing = run.folder / "gate" / "1-api.backend" / "routes-head.json"
			listing.parent.mkdir(parents=True)
			listing.write_text(json.dumps([{"method": "GET", "path": "/me", "gates": ["auth", "perm"]}]))
	await call("setup_learn", {}, Decider("later"))  # the suppression, left for later
	out = await call("setup_learn", {})
	assert out["data"]["proposal"]["key"] == {"app": "backend", "class": "plan"}
	assert "plan" in loaded().config.apps["backend"].gates.classes
	out = await call("setup_learn", {"proposal": out["data"]["proposal"]["id"], "decision": "approve"})
	assert out["ok"] and out["data"]["via"] == "chat", out
	profile = loaded()
	assert "plan" not in profile.config.apps["backend"].gates.classes
	assert profile.lock.fields["apps.backend.gates.classes"].source == "learned"
