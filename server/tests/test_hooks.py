"""The hook guard, run as the apps run it: python3 on a JSON event, against a real run registry."""

import json
import os
import subprocess
from pathlib import Path

import pytest
from conftest import pr

from gatekeeper_tools import registry
from gatekeeper_tools.model import PrState, RunState

ROOT = Path(__file__).parent.parent.parent
GUARD = ROOT / "hooks" / "guard.py"


class Machine:
	def __init__(self, root: Path):
		self.root = root
		self.env = {**os.environ, "GATEKEEPER_HOME": str(root / "home"), "GATEKEEPER_RUNS": str(root / "runs")}
		self.run = None
		(root / "elsewhere").mkdir()

	def checkout(self, slug: str) -> Path:
		"""A clone of github.com/<slug>, as far as gh can tell: a repo whose origin points there."""
		folder = self.root / "clones" / slug
		folder.mkdir(parents=True, exist_ok=True)
		subprocess.run(["git", "init", "-q", str(folder)], check=True)
		subprocess.run(["git", "-C", str(folder), "remote", "add", "origin", f"git@github.com:{slug}.git"], check=True)
		return folder

	def start_run(self, monkeypatch) -> Path:
		for key in ("GATEKEEPER_HOME", "GATEKEEPER_RUNS"):
			monkeypatch.setenv(key, self.env[key])
		self.run = registry.create("acme", "acme-api-1", [PrState(repo="acme/api", number=1, **pr("a"))])
		(self.run.folder / "src" / "api-head").mkdir(parents=True)
		(self.run.folder / "proofs" / "tla").mkdir(parents=True)
		return self.run.folder

	def end_run(self) -> None:
		registry.advance(self.run.id, RunState.torn_down)

	def _guard(self, event: dict) -> subprocess.CompletedProcess:
		return subprocess.run(
			["python3", str(GUARD)], check=False, input=json.dumps(event), capture_output=True, text=True, env=self.env, timeout=30
		)

	def claude(self, tool: str, tool_input: dict, agent: str | None = None, cwd: Path | None = None) -> str:
		event = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input, "cwd": str(cwd or self.root / "elsewhere")}
		if agent:
			event |= {"agent_id": "a1", "agent_type": agent}
		done = self._guard(event)
		assert done.returncode in (0, 2), done.stderr
		if done.returncode == 2:
			assert done.stderr.startswith("gatekeeper guard blocked: "), done.stderr
			return DENY
		if not done.stdout:
			return ALLOW
		# A warning: shown to the person and the model, and no permission decision, so the call runs as it would.
		answer = json.loads(done.stdout)
		assert answer["systemMessage"].startswith("gatekeeper guard warning (not blocked): ")
		assert answer["hookSpecificOutput"] == {"hookEventName": "PreToolUse", "additionalContext": answer["systemMessage"]}
		return WARN

	def bash(self, command: str, **kw) -> str:
		return self.claude("Bash", {"command": command}, **kw)

	def cursor(self, event: dict) -> dict:
		done = self._guard({"cwd": str(self.root / "elsewhere"), **event})
		assert done.returncode == 0, done.stderr
		return json.loads(done.stdout)


@pytest.fixture
def machine(tmp_path):
	return Machine(tmp_path)


ALLOW, WARN, DENY = "allow", "warn", "deny"


def test_idle_outside_a_run(machine):
	assert machine.bash("gh pr review 1 --approve") == ALLOW
	assert machine.bash("cat .env") == ALLOW
	assert machine.claude("mcp__github__create_pull_request_review", {}) == ALLOW


def test_github_writes_to_the_runs_repo_go_only_through_post_review(machine, monkeypatch):
	machine.start_run(monkeypatch)
	clone = machine.checkout("acme/api")
	for command in (
		"gh pr review 12 --approve",
		"gh pr comment 12 -b hi",
		"gh pr merge 12",
		"gh issue comment 12 -b hi",
		"gh api -X POST repos/acme/api/pulls/12/reviews",
		"gh api --method=PUT repos/acme/api/pulls/12/merge",
		"gh api repos/acme/api/pulls/12/reviews -f body=lgtm -f event=APPROVE",
		"gh api graphql -f query='mutation { addPullRequestReview(input: {}) { clientMutationId } }'",
		'bash -c "gh pr review 12 --approve" && ls',
		"echo $(gh pr review 12 --approve)",
		"GH_TOKEN=x /usr/local/bin/gh pr review 12 --approve",
		"gh api 'repos/{owner}/{repo}/pulls/12/reviews' -f event=COMMENT",
	):
		assert machine.bash(command, cwd=clone) == WARN, command
	# Named targets are caught from any folder.
	for command in (
		"gh pr review 12 --approve -R acme/api",
		"gh pr merge --repo=github.com/ACME/api 12",
		"gh pr comment https://github.com/acme/api/pull/12 -b hi",
		"gh api -X POST repos/acme/api/pulls/12/reviews",
		"""gh api graphql -f query='mutation { x(input: {}) { y } }' -f q2='query { repository(owner: "acme", name: "api") { id } }'""",
	):
		assert machine.bash(command) == WARN, command
	for tool in ("mcp__github__create_pull_request_review", "mcp__github__merge_pull_request"):
		assert machine.claude(tool, {"owner": "acme", "repo": "api", "pullNumber": 12}) == WARN
	# Reads stay open: the master lists prior reviews with gh api.
	for command in ("gh api repos/acme/api/pulls/12/reviews", "gh pr view 12", "gh api graphql -f query='query { viewer { login } }'"):
		assert machine.bash(command, cwd=clone) == ALLOW, command
	assert machine.claude("mcp__github__get_pull_request", {"owner": "acme", "repo": "api"}) == ALLOW
	assert machine.claude("mcp__plugin_gatekeeper_gatekeeper-tools__post_review", {}) == ALLOW


def test_other_sessions_write_to_other_repos_during_a_run(machine, monkeypatch):
	"""A drafted run must not freeze the machine: replies on another repo's PR are that session's own business."""
	folder = machine.start_run(monkeypatch)
	other = machine.checkout("acme/web")
	reply = "gh api graphql -f query='mutation($id:ID!){ resolveReviewThread(input:{threadId:$id}) { thread { id } } }' -f id=PRRT_1"
	for command in (reply, "gh pr review 7 --approve", "gh api -X POST 'repos/{owner}/{repo}/pulls/7/reviews'"):
		assert machine.bash(command, cwd=other) == ALLOW, command
		assert machine.bash(command) == ALLOW, command  # a folder that is no git repo at all
	assert machine.bash("gh pr review 7 --approve -R acme/web", cwd=machine.checkout("acme/api")) == ALLOW
	assert machine.bash("gh pr review 7 --approve -R acme/api", cwd=other) == WARN
	assert machine.claude("mcp__github__add_pull_request_review_comment", {"owner": "acme", "repo": "web"}) == ALLOW
	# The run's own agents and folders stay shut whatever the target.
	assert machine.bash(reply, cwd=other, agent="gatekeeper:gk-code") == DENY
	assert machine.bash(reply, cwd=folder / "src" / "api-head") == WARN
	assert (
		machine.claude("mcp__github__add_pull_request_review_comment", {"owner": "acme", "repo": "web"}, agent="gatekeeper:gk-code") == DENY
	)
	assert machine.claude("mcp__github__add_pull_request_review_comment", {}, cwd=folder) == WARN


def test_no_commit_or_push_in_a_run_worktree(machine, monkeypatch):
	folder = machine.start_run(monkeypatch)
	head = folder / "src" / "api-head"
	assert machine.bash("git push", cwd=head) == WARN
	assert machine.bash(f"git -C {head} commit -m wip") == WARN
	assert machine.bash(f"cd {head} && git push origin HEAD") == WARN
	assert machine.bash("git log -1", cwd=head) == ALLOW
	assert machine.bash("git commit -m 'own work'") == ALLOW
	assert machine.bash("git commit -m 'own work'", agent="gatekeeper:gk-code") == DENY


def test_no_env_dumps_or_secret_reads_in_a_run(machine, monkeypatch):
	folder = machine.start_run(monkeypatch)
	head = folder / "src" / "api-head"
	for command in ("cat .env", "head -3 api/.env.local", "tail deploy/key.pem", "printenv", "env", "less ~/.pgpass"):
		assert machine.bash(command, cwd=head) == WARN, command
		assert machine.bash(command, agent="gatekeeper:gk-security") == DENY, command
		assert machine.bash(command) == ALLOW, command  # another session, in its own folder
	assert machine.bash(f"cat {head}/.env") == WARN
	for command in ("cat .env.example", "cat README.md", "env FOO=1 ls"):
		assert machine.bash(command, cwd=head) == ALLOW, command


def test_drop_database_only_inside_an_active_run(machine, monkeypatch):
	folder = machine.start_run(monkeypatch)
	prefix = machine.run.db_prefix
	agent = "gatekeeper:gk-stress"
	assert machine.bash('psql -c "DROP DATABASE prod"', agent=agent) == DENY
	assert machine.bash("dropdb --if-exists prod", cwd=folder) == WARN
	assert machine.bash(f'psql -c "drop database if exists {prefix}head"', agent=agent) == ALLOW
	assert machine.bash(f"dropdb {prefix}head", cwd=folder) == ALLOW
	assert machine.bash(f"dropdb {prefix}head", agent=agent) == ALLOW
	# Another session drops its own databases, but never a live run's.
	assert machine.bash("dropdb --if-exists gk_row9_test") == ALLOW
	assert machine.bash('psql -c "DROP DATABASE scratch"') == ALLOW
	assert machine.bash(f"dropdb {prefix}head") == WARN


def test_agents_write_only_in_their_scope(machine, monkeypatch):
	folder = machine.start_run(monkeypatch)
	spec = {"file_path": str(folder / "proofs" / "tla" / "Jobs.tla"), "content": "---- MODULE Jobs ----"}
	in_worktree = {"file_path": str(folder / "src" / "api-head" / "tests" / "test_gk_code_x.py"), "content": ""}
	outside = {"file_path": str(machine.root / "elsewhere" / "notes.md"), "content": ""}
	assert machine.claude("Write", spec, agent="gatekeeper:gk-tla") == ALLOW
	assert machine.claude("Edit", in_worktree, agent="gatekeeper:gk-tla") == DENY
	assert machine.claude("Write", {"file_path": "../../x.tla"}, agent="gatekeeper:gk-tla", cwd=folder / "proofs" / "tla") == DENY
	assert machine.claude("Write", in_worktree, agent="gatekeeper:gk-code") == ALLOW
	assert machine.claude("Write", outside, agent="gatekeeper:gk-code") == DENY
	assert machine.claude("Write", outside) == ALLOW
	machine.end_run()
	assert machine.claude("Write", spec, agent="gatekeeper:gk-tla") == DENY


def test_agents_reach_only_this_machine(machine, monkeypatch):
	machine.start_run(monkeypatch)
	agent = "gatekeeper:gk-security"
	assert machine.bash("curl -s http://127.0.0.1:41000/health", agent=agent) == ALLOW
	assert machine.bash("curl -s https://example.com/", agent=agent) == DENY
	assert machine.bash('curl -s "$TARGET"', agent=agent) == DENY
	assert machine.bash("curl -s https://example.com/") == ALLOW


def test_cursor_answers_in_its_own_format(machine, monkeypatch):
	assert machine.cursor({"hook_event_name": "beforeShellExecution", "command": "gh pr merge 3"}) == {"continue": True}
	machine.start_run(monkeypatch)
	assert machine.cursor({"hook_event_name": "beforeShellExecution", "command": "gh pr merge 3"}) == {"continue": True}
	# Cursor never names the agent, so every rule warns: a continue with messages, never a deny or an allow.
	warned = machine.cursor({"hook_event_name": "beforeShellExecution", "command": "gh pr merge 3 -R acme/api"})
	assert warned["continue"] is True and "permission" not in warned
	assert warned["user_message"] == warned["agent_message"] and "post_review" in warned["agent_message"]
	mcp = {"hook_event_name": "beforeMCPExecution", "tool_name": "create_pull_request_review", "mcp_server_name": "github"}
	assert "permission" not in machine.cursor({**mcp, "tool_input": '{"owner": "acme", "repo": "api"}'})
	assert machine.cursor({**mcp, "tool_input": '{"owner": "acme", "repo": "web"}'}) == {"continue": True}
	assert machine.cursor({"hook_event_name": "beforeShellExecution", "command": "ls"}) == {"continue": True}


def test_an_unposted_run_never_blocks_the_person(machine, monkeypatch):
	"""A run left drafted for days must not stop its owner: every rule warns them, and blocks only the run's agents."""
	folder = machine.start_run(monkeypatch)
	head = folder / "src" / "api-head"
	for command, cwd in (
		("gh pr review 12 --approve -R acme/api", None),
		("gh pr edit 12 --title x -R acme/api", None),
		("git push", head),
		("cat .env", head),
		(f"dropdb {machine.run.db_prefix}head", None),
	):
		assert machine.bash(command, cwd=cwd) == WARN, command
		assert machine.bash(command, cwd=cwd, agent="gatekeeper:gk-code") in (DENY, ALLOW), command
	assert machine.bash("gh pr review 12 --approve -R acme/api", agent="gatekeeper:gk-code") == DENY


def test_both_apps_run_the_guard():
	claude = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]
	assert any("hooks/guard.py" in h["command"] for entry in claude for h in entry["hooks"])
	assert {"Bash", "Write", "Edit"} <= set(claude[0]["matcher"].split("|"))
	manifest = json.loads((ROOT / ".cursor-plugin" / "plugin.json").read_text())
	cursor = json.loads((ROOT / manifest["hooks"]).read_text())["hooks"]
	for event in ("beforeShellExecution", "beforeMCPExecution"):
		assert all("hooks/guard.py" in h["command"] for h in cursor[event])
