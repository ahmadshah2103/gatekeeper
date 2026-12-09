"""Write agents/*.md (Claude Code), cursor/agents/*.md (Cursor) and hooks/agents.json from agents.src.yml.

hooks/agents.json maps each agent to its write scope, which hooks/guard.py enforces.

Usage:
	uv run --project server python scripts/gen_agents.py          # write files
	uv run --project server python scripts/gen_agents.py --check  # exit 1 if any file differs
"""

import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
HEADER = "<!-- Generated from agents.src.yml by scripts/gen_agents.py. Do not edit. -->"
SCOPES = {"proofs", "run"}


def body(agent: dict) -> str:
	return (
		f"{HEADER}\n\n"
		f"Load the `{agent['skill']}` skill and follow it. "
		"Use only the gatekeeper-tools MCP tools for builds, databases, HTTP calls, and findings.\n"
	)


def frontmatter(fields: dict) -> str:
	return "---\n" + yaml.safe_dump(fields, sort_keys=False, width=1000) + "---\n"


def render(agent: dict, tiers: dict) -> dict[str, str]:
	if agent["writes"] not in SCOPES:
		raise SystemExit(f"{agent['name']}: writes must be one of {sorted(SCOPES)}, not {agent['writes']!r}")
	model = tiers[agent["tier"]]
	claude = {"name": agent["name"], "description": agent["description"], "model": model["claude"], "effort": agent["effort"]}
	# Every agent writes proof files, so none can be readonly. Cursor has no narrower switch.
	cursor = {"name": agent["name"], "description": agent["description"], "model": model["cursor"], "readonly": False}
	name = agent["name"]
	return {
		f"agents/{name}.md": frontmatter(claude) + "\n" + body(agent),
		f"cursor/agents/{name}.md": frontmatter(cursor) + "\n" + body(agent),
	}


def expected() -> dict[str, str]:
	src = yaml.safe_load((ROOT / "agents.src.yml").read_text())
	files: dict[str, str] = {}
	for agent in src["agents"]:
		files.update(render(agent, src["tiers"]))
	files["hooks/agents.json"] = json.dumps({agent["name"]: agent["writes"] for agent in src["agents"]}, indent=2) + "\n"
	return files


def main() -> int:
	files = expected()
	existing = {str(p.relative_to(ROOT)) for d in ("agents", "cursor/agents") for p in (ROOT / d).glob("*.md")}
	if "--check" in sys.argv:
		stale = sorted(path for path, text in files.items() if not (ROOT / path).exists() or (ROOT / path).read_text() != text)
		extra = sorted(existing - set(files))
		for path in stale:
			print(f"stale or edited: {path}")
		for path in extra:
			print(f"not in agents.src.yml: {path}")
		return 1 if stale or extra else 0
	for path in existing - set(files):
		(ROOT / path).unlink()
	for path, text in files.items():
		(ROOT / path).parent.mkdir(parents=True, exist_ok=True)
		(ROOT / path).write_text(text)
	print(f"wrote {len(files)} files")
	return 0


if __name__ == "__main__":
	sys.exit(main())
