"""`setup_propose`: a scripted person confirms the scan, answers batches of questions, and the profile written loads."""

import json
import shutil
import subprocess
from pathlib import Path

import mcp.types as t
import pytest
import yaml
from mcp.client.client import Client

from gatekeeper_tools import config
from gatekeeper_tools.server import mcp

FIXTURES = Path(__file__).parent / "fixtures"
WS = "shop"
SLUG = "acme/api"
# What the person types for the fields the scan of fastapi_app could not answer. The rest take the form's default.
ANSWERS = {
	"apps.backend.actors.free_actor": "free-owner",
	"apps.backend.actors.other_tenant": "other-owner",
	"apps.backend.actors.suspended": "{suspended: 403}",
	"apps.backend.gates.control": "{method: GET, path: /reports, free_actor_status: 402}",
}


class Person:
	"""Answers each form: approves the screen and any overwrite, and types `answers`, or the default, per question.
	`cancel` holds prompt openings the person walks away from."""

	def __init__(self, answers=None, cancel=(), approve=True):
		self.answers, self.cancel, self.approve, self.shown = answers or ANSWERS, cancel, approve, []

	async def __call__(self, context, params):
		self.shown.append(params.message)
		if self.cancel and params.message.startswith(self.cancel):
			return t.ElicitResult(action="cancel")
		props = params.requested_schema["properties"]
		content = {key: prop["default"] for key, prop in props.items() if "default" in prop}
		if "approve" in props:
			content["approve"] = self.approve
		for key, prop in props.items():
			field = prop.get("description", "").split(":")[0]
			if field in self.answers:
				content[key] = self.answers[field]
		return t.ElicitResult(action="accept", content=content)


@pytest.fixture
def repo(tmp_path, monkeypatch):
	for key, sub in (("GATEKEEPER_HOME", "home"), ("GATEKEEPER_CONFIG", "config"), ("GATEKEEPER_RUNS", "runs")):
		monkeypatch.setenv(key, str(tmp_path / sub))
	(tmp_path / "github.json").write_text("{}")
	monkeypatch.setenv("GATEKEEPER_GITHUB_FIXTURE", str(tmp_path / "github.json"))
	root = tmp_path / "checkout"
	shutil.copytree(FIXTURES / "fastapi_app", root)
	subprocess.run(["git", "init", "-q", str(root)], check=True)
	return root.resolve()


async def propose(root: Path, person=None, mode="auto", **args) -> dict:
	options = {"elicitation_callback": person} if person else {}
	async with Client(mcp, mode=mode, **options) as client:
		result = await client.call_tool("setup_propose", {"repo_path": str(root), "slug": SLUG, "workspace": WS, **args})
	return result.structured_content or json.loads(result.content[0].text)


async def until_done(root: Path, person, mode="auto") -> dict:
	for _ in range(6):
		out = await propose(root, person, mode)
		assert out["ok"], out
		if out["data"]["next"] == "done":
			return out
	raise AssertionError(f"setup did not finish: {out}")


def relay(out: dict, typed: dict | None = None) -> dict:
	"""What the skill passes on for a client that cannot ask: the person's reply to each question shown."""
	typed = {**ANSWERS, **(typed or {})}
	return {q["field"]: typed.get(q["field"], q["default"]) for q in out["data"]["questions"]}


def loaded() -> config.RepoProfile:
	return config.load_workspace(WS).repo(SLUG)


def test_a_bearer_token_source_is_not_a_secret():
	assert config.find_secrets({"auth": {"token_from": "json:access_token"}}) == []
	assert config.find_secrets({"auth": {"token_from": "json:ghp_" + "a" * 36}}) == ["auth.token_from"]


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_a_stopped_interview_resumes_at_the_next_batch_and_writes_a_profile_that_loads(repo, mode):
	walks_away = Person(cancel=("Batch 2:",))
	out = await propose(repo, walks_away, mode)
	assert out["ok"] and out["data"]["next"] == "batch", out
	assert walks_away.shown[0].startswith(f"{SLUG} at {repo}: what setup found")
	assert "apps.backend.db.migrate = uv run alembic upgrade head  [found]" in walks_away.shown[0]
	assert ".github/workflows/ci.yml:18 uv run alembic upgrade head" in walks_away.shown[0]
	out = await propose(repo, walks_away, mode)
	assert out["ok"] and out["data"]["batch"] == 2, out
	assert walks_away.shown[1].startswith("Batch 1:")
	out = await propose(repo, walks_away, mode)
	assert out["refusal"]["code"] == "cancelled"
	assert not (repo / ".gatekeeper").exists()

	back = Person()
	out = await until_done(repo, back, mode)
	assert [s.split(":")[0] for s in back.shown] == ["Batch 2", "Batch 3"]  # neither the screen nor batch 1 again
	assert out["data"]["git_add"] == f"git -C {repo} add .gatekeeper"

	profile = loaded()
	app = profile.config.apps["backend"]
	assert profile.config.base_branch.default == "main"
	assert app.db.migrate == "uv run alembic upgrade head"
	assert app.auth.token_from == "json:access_token"
	assert app.actors.free_actor == "free-owner"
	assert app.actors.roles["free-owner"].expect == {"plan": 402}
	assert app.actors.roles["suspended"].expect == {"any": 403}
	assert app.gates.control.path == "/reports"
	assert profile.status("apps.backend.db.migrate") == "confirmed"
	assert profile.lock.fields["apps.backend.actors.free_actor"].source == "asked"
	assert profile.status("apps.backend.actors.roles.owner.login") == "default"


async def test_batches_hold_at_most_five_questions_grouped_by_theme(repo):
	person = Person()
	await until_done(repo, person)
	batches = [s for s in person.shown if s.startswith("Batch")]
	counts = [sum(line[:1].isdigit() for line in b.splitlines()) for b in batches]
	assert counts == [3, 5, 1]
	assert "apps.backend.actors.free_actor" in batches[1] and "tools.tla" in batches[2]
	assert (await propose(repo, person))["data"]["next"] == "done"
	assert (await propose(repo, restart=True))["data"]["next"] == "screen"


async def test_without_elicitation_the_skill_relays_the_persons_replies(repo):
	out = await propose(repo)
	assert out["data"]["next"] == "screen" and "apps.backend.db.migrate" in out["data"]["screen"]
	out = await propose(repo, approve_screen=True, change=["db.migrate"])
	changed = next(q for q in out["data"]["questions"] if q["field"] == "apps.backend.db.migrate")
	assert changed["default"] == "uv run alembic upgrade head"

	assert (await propose(repo, answers={"tools.tla": "off"}))["refusal"]["code"] == "bad_input"
	out = await propose(repo, answers=relay(out, {"base_branch.default": "skip", "apps.backend.db.migrate": "uv run alembic upgrade heads"}))
	[again] = out["data"]["questions"]
	assert again["field"] == "base_branch.default" and again["note"].startswith("Required")
	out = await propose(repo, answers=relay(out))

	token = {"apps.backend.scratch.env_set": "{API_TOKEN: ghp_" + "a" * 36 + "}"}
	out = await propose(repo, answers=relay(out, token))
	unsaved = next(q for q in out["data"]["questions"] if q["field"] == "apps.backend.scratch.env_set")
	assert "secret" in unsaved["note"]
	assert "ghp_" not in Path(out["data"]["state_file"]).read_text()
	out = await propose(repo, answers=relay(out, {"apps.backend.scratch.env_set": "skip"}))
	assert out["data"]["next"] == "done", out
	assert out["data"]["gaps"] == ["apps.backend.scratch.env_set"]
	app = loaded().config.apps["backend"]
	assert app.db.migrate == "uv run alembic upgrade heads"
	assert app.scratch.env_set == {}


async def test_a_field_the_loader_rejects_is_asked_again(repo):
	person = Person(answers={**ANSWERS, "apps.backend.actors.free_actor": "skip"})
	for _ in range(4):
		out = await propose(repo, person)
	assert out["data"]["reopened"] == ["apps.backend.actors.free_actor", "apps.backend.gates.control"]
	assert not (repo / ".gatekeeper").exists()
	person.answers = ANSWERS
	out = await propose(repo, person)
	assert out["data"]["next"] == "done", out
	assert "config loader rejected" in person.shown[-1]
	assert loaded().config.apps["backend"].actors.free_actor == "free-owner"


async def test_an_existing_profile_is_replaced_only_after_the_person_says_so(repo):
	old = repo / ".gatekeeper" / "config.yml"
	old.parent.mkdir()
	old.write_text("old: true\n")
	out = await propose(repo, approve_screen=True)
	for _ in range(3):
		out = await propose(repo, answers=relay(out))
	assert out["data"]["next"] == "write", out
	assert (await propose(repo))["refusal"]["code"] == "no_elicitation"
	assert (await propose(repo, Person(approve=False)))["refusal"]["code"] == "not_confirmed"
	assert old.read_text() == "old: true\n"
	keeper = Person()
	out = await propose(repo, keeper)
	assert out["data"]["next"] == "done" and keeper.shown[0].startswith("Setup is ready to write the profile. Replace")
	assert yaml.safe_load(old.read_text())["repo"] == SLUG
	assert loaded().config.name == "api"
