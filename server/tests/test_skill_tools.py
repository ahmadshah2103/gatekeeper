"""Skills and agents name only tools the server registers, and only profile fields the config defines.

Any backticked snake_case word in a skill or agent must be a registered tool, or a word the server itself defines:
a tool's argument or result field, an enum value, a refusal code, a run state, a config or finding field.
A word outside all of these is most likely a tool that does not exist, so the test fails on it.
"""

import re
from pathlib import Path

import pytest
import yaml
from mcp.client.client import Client

from gatekeeper_tools.config import RepoConfig
from gatekeeper_tools.findings import Finding, Outcome
from gatekeeper_tools.model import RefusalCode, RunState
from gatekeeper_tools.runs import Delta
from gatekeeper_tools.server import mcp

ROOT = Path(__file__).parent.parent.parent
SOURCE = ROOT / "server" / "gatekeeper_tools"
TEXTS = sorted(
	[*ROOT.glob("skills/**/*.md"), *ROOT.glob("agents/*.md"), *ROOT.glob("cursor/agents/*.md"), *ROOT.glob("cursor/commands/*.md")]
)
# The slash commands. In Claude Code each is the skill of that name; in Cursor, a command file that loads it.
COMMANDS = {"gatekeeper", "gatekeeper-setup", "gatekeeper-post"}

# Result keys the tools return that no schema lists. Each must still appear in the server source.
RESULT_KEYS = {"moved_to_body", "must_run", "nothing_to_fuzz", "profile_dir"}
# Words from outside the server: GitHub's names, and example test names in the briefs.
OUTSIDE = {"pull_request_target"}

WORD = re.compile(r"`([a-z][a-z0-9]*(?:_[a-z0-9]+)+)`")
PREFIXED = re.compile(r"mcp__gatekeeper-tools__([A-Za-z0-9_]+)")
PLACEHOLDER = re.compile(r"\{profile\.([a-z_.]+)\}")


def _walk(node, out: set[str]) -> None:
	"""Every property name, enum value and const in a JSON schema."""
	if isinstance(node, dict):
		for key, value in node.items():
			if key == "properties" and isinstance(value, dict):
				out.update(value)
			elif key == "enum" and isinstance(value, list):
				out.update(v for v in value if isinstance(v, str))
			elif key == "const" and isinstance(value, str):
				out.add(value)
			_walk(value, out)
	elif isinstance(node, list):
		for value in node:
			_walk(value, out)


@pytest.fixture
async def tools():
	async with Client(mcp) as client:
		return (await client.list_tools()).tools


def _vocabulary(tools) -> set[str]:
	words: set[str] = set()
	for tool in tools:
		_walk(tool.input_schema, words)
		_walk(tool.output_schema or {}, words)
	_walk(RepoConfig.model_json_schema(), words)
	_walk(Finding.model_json_schema(), words)
	for enum in (RefusalCode, RunState, Delta, Outcome):
		words.update(member.value for member in enum)
	return words


def test_there_are_skills_and_agents_to_check():
	names = {p.relative_to(ROOT).as_posix() for p in TEXTS}
	assert "skills/gatekeeper/SKILL.md" in names
	assert any(n.startswith("agents/") for n in names)


async def test_every_named_tool_is_registered(tools):
	registered = {tool.name for tool in tools}
	known = registered | _vocabulary(tools) | RESULT_KEYS | OUTSIDE
	unknown = []
	for path in TEXTS:
		text = path.read_text()
		for word in WORD.findall(text):
			if word not in known and not word.startswith("test_"):
				unknown.append(f"{path.relative_to(ROOT)}: `{word}`")
		for name in PREFIXED.findall(text):
			if name not in registered:
				unknown.append(f"{path.relative_to(ROOT)}: mcp__gatekeeper-tools__{name}")
	assert not unknown, "not a registered tool or a server word:\n" + "\n".join(unknown)


def test_result_keys_are_still_returned_by_the_server():
	source = "\n".join(p.read_text() for p in SOURCE.rglob("*.py"))
	stale = sorted(k for k in RESULT_KEYS if not re.search(rf"\b{k}\b", source))
	assert not stale, f"allowed as result keys but no longer in the server: {stale}"


def _resolve(schema: dict, node: dict) -> dict:
	"""Follow a $ref, a nullable anyOf, or a dict's value type down to an object schema."""
	while True:
		if "$ref" in node:
			node = schema["$defs"][node["$ref"].rsplit("/", 1)[-1]]
		elif "anyOf" in node:
			node = next((n for n in node["anyOf"] if n.get("type") != "null"), {})
		elif "properties" not in node and (values := [*node.get("patternProperties", {}).values()]):
			node = values[0]
		elif "properties" not in node and isinstance(node.get("additionalProperties"), dict):
			node = node["additionalProperties"]
		else:
			return node


def test_every_profile_placeholder_is_a_config_field():
	schema = RepoConfig.model_json_schema()
	# `app` stands for the app in play, one entry of `apps`; `dir` is the profile folder workspace_show returns.
	apps = schema["properties"]["apps"]
	bad = []
	for path in TEXTS:
		for dotted in PLACEHOLDER.findall(path.read_text()):
			parts = dotted.split(".")
			if parts == ["dir"]:
				continue
			node = _resolve(schema, apps) if parts[0] == "app" else schema
			for part in parts[1:] if parts[0] == "app" else parts:
				props = _resolve(schema, node).get("properties", {})
				if part not in props:
					bad.append(f"{path.relative_to(ROOT)}: {{profile.{dotted}}}")
					break
				node = props[part]
	assert not bad, "placeholders the config does not define:\n" + "\n".join(bad)


def _frontmatter(path: Path) -> dict:
	return yaml.safe_load(path.read_text().split("---")[1])


def test_every_command_loads_a_skill_that_exists():
	files = {p.stem: p for p in (ROOT / "cursor" / "commands").glob("*.md")}
	assert set(files) == COMMANDS
	for name, path in files.items():
		assert _frontmatter(path)["name"] == name
		loaded = re.findall(r"Load the `([a-z-]+)` skill", path.read_text())
		assert loaded == [name], f"{path.name} must load the `{name}` skill"
	for name in COMMANDS:
		skill = ROOT / "skills" / name / "SKILL.md"
		assert skill.exists(), f"/{name} names a skill that does not exist"
		front = _frontmatter(skill)
		assert front["name"] == name and front.get("argument-hint"), f"{skill.relative_to(ROOT)} needs its name and an argument-hint"
