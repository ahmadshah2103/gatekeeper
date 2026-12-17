"""Gatekeeper's hook guard: Claude Code PreToolUse, Cursor beforeShellExecution and beforeMCPExecution.

The server's own refusals are the primary control. This guard is the second line (plan §9.4). It acts only on calls
that belong to an active run: a gatekeeper agent's calls, commands run inside a run's folder, and GitHub writes to a
repo one of the runs reviews. Every other session on the machine goes untouched.

It blocks only a gatekeeper agent, which runs on its own. Your own calls are never blocked: they go ahead with a
warning, to you and to the model, so an unposted run never stops your work. Claude Code names the agent to hooks;
Cursor does not, so in Cursor every rule warns. The rules:

- GitHub review, comment and merge writes outside post_review: `gh pr review|comment|merge|...`, `gh issue comment`,
  any `gh api` call that writes, and GitHub MCP tools that create reviews or comments. The target repo comes from
  `-R`, a `repos/<owner>/<repo>` path, a github.com URL or a GraphQL owner and name, else from the folder's remotes.
- `git commit` and `git push` in a run folder (a gatekeeper agent: anywhere).
- Reading env and key files with cat, head, tail and the like, and dumping the environment.
- `DROP DATABASE` or `dropdb` on a database outside every active run's prefix. Any session is warned before a drop of an
  active run's own database: those go through run_teardown.

For a gatekeeper agent only, it also blocks:

- A file write outside the agent's scope in hooks/agents.json: the run's proofs/ folder, or the whole run folder.
- curl or wget to anything but a full http(s) URL on this machine.

Standard library only, so it runs on any python3. It reads the run registry read-only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

SCOPES: dict[str, str] = json.loads((Path(__file__).parent / "agents.json").read_text())
ENDED = ("posted", "torn_down")
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
WRAPPERS = {"sudo", "env", "command", "exec", "time", "nohup", "nice"}
SHELLS = {"bash", "sh", "zsh", "dash"}
READERS = {"cat", "head", "tail", "less", "more", "bat", "nl", "strings", "xxd", "od", "base64", "tac"}
GH_PR_WRITES = {"review", "comment", "merge", "close", "reopen", "edit", "ready"}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
SAFE_ENV_SUFFIXES = (".example", ".sample", ".template", ".dist")
SECRET_NAMES = {"id_rsa", "id_ed25519", "id_ecdsa", ".netrc", ".pgpass", "credentials"}
DROP = re.compile(r"\bdrop\s+database\s+(?:if\s+exists\s+)?[\"'`]?([\w$-]+)", re.IGNORECASE)
GH_URL = re.compile(r"github\.com[/:]([\w.-]+?/[\w.-]+?)(?:\.git)?(?=[/\s\"'#?]|$)", re.MULTILINE)
GH_API_PATH = re.compile(r"(?:^|/)repos/([\w.-]+/[\w.-]+)(?:/|$)")
GQL_REPO = re.compile(r"owner\s*:\s*\"([\w.-]+)\"\s*,?\s*name\s*:\s*\"([\w.-]+)\"")
GITHUB_WRITE_TOOL = re.compile(
	r"(create|add|submit|post|reply|update)\w*(review|comment)|(review|comment)\w*(create|add|submit|post|reply)|merge_pull"
)


@dataclass
class Run:
	id: str
	folder: Path
	repos: frozenset[str]  # owner/name of each PR the run reviews, lowercase

	@property
	def db_prefix(self) -> str:
		return f"gk_{hashlib.sha256(self.id.encode()).hexdigest()[:8]}_"


@dataclass
class Call:
	app: str  # "claude" or "cursor"
	kind: str  # "shell", "write" or "mcp"
	value: str  # the command, the file path, or the MCP tool name
	server: str  # the MCP server, when kind is "mcp"
	cwd: Path
	agent: str | None  # a gatekeeper agent's name, such as gk-tla
	args: dict  # an MCP call's input; empty otherwise


def active_runs() -> list[Run]:
	home = Path(os.environ.get("GATEKEEPER_HOME", Path.home() / ".cache" / "gatekeeper"))
	db = home / "registry.sqlite"
	if not db.exists():
		return []
	conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=5)
	try:
		rows = conn.execute(f"SELECT id, folder, prs FROM runs WHERE state NOT IN ({','.join('?' * len(ENDED))})", ENDED).fetchall()
	finally:
		conn.close()
	return [
		Run(run_id, Path(folder).resolve(), frozenset(p["repo"].lower() for p in json.loads(prs)))
		for run_id, folder, prs in rows
		if Path(folder).is_dir()
	]


def parse(raw: dict) -> Call | None:
	event = raw.get("hook_event_name")
	cwd = Path(raw.get("cwd") or os.getcwd())
	if event == "PreToolUse":
		tool, args = raw.get("tool_name", ""), raw.get("tool_input") or {}
		agent_type = raw.get("agent_type") or ""
		name = agent_type.rsplit(":", 1)[-1]
		agent = name if name in SCOPES or agent_type.startswith("gatekeeper:") else None
		if tool == "Bash":
			return Call("claude", "shell", args.get("command", ""), "", cwd, agent, {})
		if tool in WRITE_TOOLS:
			return Call("claude", "write", args.get("file_path") or args.get("notebook_path") or "", "", cwd, agent, {})
		if tool.startswith("mcp__"):
			_, server, name = tool.split("__", 2) if tool.count("__") >= 2 else ("", "", tool)
			return Call("claude", "mcp", name, server, cwd, agent, args if isinstance(args, dict) else {})
		return None
	if event == "beforeShellExecution":
		return Call("cursor", "shell", raw.get("command", ""), "", cwd, None, {})
	if event == "beforeMCPExecution":
		args = raw.get("tool_input") or {}
		if isinstance(args, str):
			try:
				args = json.loads(args)
			except ValueError:
				args = {"raw": args}
		args = args if isinstance(args, dict) else {}
		return Call("cursor", "mcp", raw.get("tool_name", ""), raw.get("mcp_server_name", ""), cwd, None, args)
	return None


def commands(text: str) -> list[list[str]]:
	"""Split a shell line into simple commands, words unquoted. Inner `sh -c` and `eval` text is split too."""
	text = text.replace("\n", " ; ").replace("`", " ; ")
	try:
		lex = shlex.shlex(text, posix=True, punctuation_chars=True)
		lex.whitespace_split = True
		tokens = list(lex)
	except ValueError:
		tokens = re.sub(r"[;&|()]", " ; ", text).split()
	out: list[list[str]] = []
	words: list[str] = []
	for token in [*tokens, ";"]:
		if token and set(token) <= set(";&|()"):
			out.extend(_unwrap(words))
			words = []
		elif token != "$":
			words.append(token)
	return out


def _unwrap(words: list[str]) -> list[list[str]]:
	while words and (re.match(r"^\w+=", words[0]) or Path(words[0]).name in WRAPPERS and len(words) > 1):
		words = words[1:]
	if not words:
		return []
	head = Path(words[0]).name
	if head in SHELLS and "-c" in words[:-1]:
		return commands(words[words.index("-c") + 1])
	if head == "eval":
		return commands(" ".join(words[1:]))
	return [[head, *words[1:]]]


def inside(path: Path, folder: Path) -> bool:
	return path == folder or folder in path.parents


def gh_write(words: list[str]) -> bool:
	positional = [w for w in words[1:] if not w.startswith("-")]
	if positional[:1] == ["pr"] and positional[1:2] and positional[1] in GH_PR_WRITES:
		return True
	if positional[:2] == ["issue", "comment"]:
		return True
	if positional[:1] != ["api"]:
		return False
	method, fields = None, []
	for i, word in enumerate(words):
		if word in ("-X", "--method") and i + 1 < len(words):
			method = words[i + 1]
		elif word.startswith("--method="):
			method = word.split("=", 1)[1]
		elif word.startswith("-X") and len(word) > 2:
			method = word[2:]
		elif word in ("-f", "-F", "--field", "--raw-field", "--input") and i + 1 < len(words):
			fields.append(words[i + 1])
		elif word.startswith(("--field=", "--raw-field=", "--input=")):
			fields.append(word.split("=", 1)[1])
	if "graphql" in positional:
		return any("mutation" in f for f in fields)
	# gh api sends GET unless told otherwise, and POST once any field or input is given.
	return (method or ("POST" if fields else "GET")).upper() != "GET"


def gh_targets(words: list[str], cwd: Path) -> set[str]:
	"""The repos a gh command acts on: what it names, else what gh would pick from the folder's remotes."""
	for i, word in enumerate(words):
		value = words[i + 1] if word in ("-R", "--repo") and i + 1 < len(words) else ""
		value = word.split("=", 1)[1] if word.startswith("--repo=") else value
		if value:
			return {"/".join(value.lower().rstrip("/").split("/")[-2:])}
	named = {m.group(1).lower() for w in words[1:] for m in [GH_API_PATH.search(w) or GH_URL.search(w)] if m}
	named |= {f"{o}/{n}".lower() for w in words[1:] for o, n in GQL_REPO.findall(w)}
	return named or folder_repos(cwd)


def folder_repos(cwd: Path) -> set[str]:
	try:
		done = subprocess.run(
			["git", "-C", str(cwd), "config", "--get-regexp", r"^remote\..*\.url$"],
			check=False,
			capture_output=True,
			text=True,
			timeout=5,
		)
	except (OSError, subprocess.SubprocessError):
		return set()
	return {m.group(1).lower() for m in GH_URL.finditer(done.stdout)}


def in_a_run(path: Path, runs: list[Run]) -> bool:
	path = path.resolve()
	return any(inside(path, run.folder) for run in runs)


def git_sub(words: list[str], cwd: Path) -> tuple[str, Path]:
	where, i = cwd, 1
	while i < len(words):
		word = words[i]
		if word == "-C" and i + 1 < len(words):
			where = cwd / words[i + 1]
			i += 2
		elif word in ("-c", "--git-dir", "--work-tree") and i + 1 < len(words):
			i += 2
		elif word.startswith("-"):
			i += 1
		else:
			return word, where
	return "", where


def secret_file(word: str) -> bool:
	name = Path(word).name
	if name == ".env" or name.startswith(".env.") and not name.endswith(SAFE_ENV_SUFFIXES):
		return True
	return name in SECRET_NAMES or name.endswith((".pem", ".key", ".p12", ".pfx"))


def check_shell(call: Call, runs: list[Run]) -> str | None:
	cwd = call.cwd
	prefixes = tuple(run.db_prefix for run in runs)

	def owned(where: Path) -> bool:
		return bool(call.agent) or in_a_run(where, runs)

	def drop(name: str, where: Path) -> str | None:
		if owned(where) and not name.startswith(prefixes or ("gk_",)):
			return f"{name} is outside every active gatekeeper run's prefix; run DBs drop through run_teardown."
		if not owned(where) and prefixes and name.startswith(prefixes):
			return f"{name} belongs to an active gatekeeper run; dropping it breaks that run. run_teardown drops it cleanly."
		return None

	for match in DROP.finditer(call.value):
		if reason := drop(match.group(1), cwd):
			return reason
	for words in commands(call.value):
		head = words[0]
		if head == "cd" and len(words) > 1:
			cwd = cwd / words[1]
		elif head == "gh" and gh_write(words):
			repos = gh_targets(words, cwd)
			hit = sorted({run.id for run in runs if run.repos & repos})
			if owned(cwd) or hit:
				which = f" (run {', '.join(hit)})" if hit else ""
				return f"this writes to GitHub during a gatekeeper run{which}. A review posts through post_review, which asks you first: /gatekeeper-post <run>."
		elif head == "git":
			sub, where = git_sub(words, cwd)
			if sub in ("commit", "push") and owned(where):
				return f"git {sub} in a gatekeeper run's worktree or from its agent: reviews never change the PR."
		elif head in READERS and any(secret_file(w) and (owned(cwd) or in_a_run(cwd / w, runs)) for w in words[1:]):
			return "this reads an env or key file inside a gatekeeper run; its secrets can land in the transcript. The server loads them in the child process only."
		elif head in ("printenv", "env") and owned(cwd):
			return "this dumps the environment inside a gatekeeper run; it can print secrets."
		elif head == "dropdb":
			name = next((w for w in reversed(words[1:]) if not w.startswith("-")), "")
			if reason := drop(name, cwd):
				return reason
		elif head in ("curl", "wget") and call.agent:
			urls = [w for w in words[1:] if "://" in w]
			if not urls or any(urlsplit(u).hostname not in LOCAL_HOSTS for u in urls):
				return f"{head} from a gatekeeper agent may reach only a full http://127.0.0.1 URL. Use http_as or run_script for the run's servers."
	return None


def check_write(call: Call, runs: list[Run]) -> str | None:
	if not call.agent:
		return None
	scope = SCOPES.get(call.agent, "proofs")
	path = (call.cwd / call.value).resolve()
	allowed = [run.folder / "proofs" if scope == "proofs" else run.folder for run in runs]
	if any(inside(path, folder) for folder in allowed):
		return None
	where = "the run's proofs/ folder" if scope == "proofs" else "the run folder"
	return f"{call.agent} writes only inside {where} of an active gatekeeper run, not {path}."


def check_mcp(call: Call, runs: list[Run]) -> str | None:
	if "gatekeeper" in call.server or "github" not in call.server.lower():
		return None
	if not GITHUB_WRITE_TOOL.search(call.value.lower()):
		return None
	owner, repo = call.args.get("owner"), call.args.get("repo")
	repos = {f"{owner}/{repo}".lower()} if owner and repo else {m.group(1).lower() for m in GH_URL.finditer(json.dumps(call.args))}
	if call.agent or in_a_run(call.cwd, runs) or any(run.repos & repos for run in runs):
		return "this writes a GitHub review, comment or merge during a gatekeeper run. A review posts through post_review, which asks you first: /gatekeeper-post <run>."
	return None


def decide(call: Call, runs: list[Run]) -> str | None:
	if not call.agent and not runs:
		return None
	if call.kind == "shell":
		return check_shell(call, runs)
	if call.kind == "write":
		return check_write(call, runs)
	return check_mcp(call, runs)


def main() -> int:
	call = parse(json.loads(sys.stdin.read() or "{}"))
	reason = decide(call, active_runs()) if call else None
	if not call or not reason:
		if call and call.app == "cursor":
			print(json.dumps({"continue": True}))
		return 0
	block = call.agent is not None
	message = f"gatekeeper guard {'blocked' if block else 'warning (not blocked)'}: {reason}"
	if call.app == "cursor":
		# A warning is a continue with messages, never "allow": an allow could skip the person's own approval prompt.
		answer = {"permission": "deny"} if block else {"continue": True}
		print(json.dumps({**answer, "user_message": message, "agent_message": message}))
		return 0
	if block:
		print(message, file=sys.stderr)
		return 2
	# No permissionDecision: the person's own permission flow runs as it would without the hook.
	print(json.dumps({"systemMessage": message, "hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": message}}))
	return 0


if __name__ == "__main__":
	sys.exit(main())
