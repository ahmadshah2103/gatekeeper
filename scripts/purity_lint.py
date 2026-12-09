"""Fail when the generic core names a workspace.

The terms come from outside the repo, so the repo never has to name what it must not name:
- every workspace configured on this machine: its name, repo owners and names, profile short names of five or more
  characters, and the domains of its actor logins;
- GATEKEEPER_PURITY_TERMS, a comma-separated list, for CI where no workspace is configured.

Usage: python scripts/purity_lint.py [repo root]. Exits 1 and prints file:line for each hit.
"""

import os
import re
import sys
from pathlib import Path

import yaml

SCANNED = ["server/gatekeeper_tools", "server/assets", "skills", "reference", "agents", "cursor/agents", "docs", "README.md", "agents.src.yml", ".claude-plugin", ".cursor-plugin", "examples"]
SUFFIXES = {".py", ".md", ".yml", ".yaml", ".json", ".toml", ".txt", ".sh", ".mjs", ".ts"}
MIN_LEN = 5


def config_dir() -> Path:
	return Path(os.environ.get("GATEKEEPER_CONFIG", Path.home() / ".config" / "gatekeeper"))


def _profile_terms(path: Path) -> set[str]:
	data = yaml.safe_load(path.read_text()) or {}
	terms = {data.get("name", "")}
	for app in (data.get("apps") or {}).values():
		for actor in ((app.get("actors") or {}).get("roles") or {}).values():
			login = actor.get("login", "")
			terms.add(login.split("@", 1)[1] if "@" in login else login)
	return terms


def terms() -> set[str]:
	found = {t.strip() for t in os.environ.get("GATEKEEPER_PURITY_TERMS", "").split(",")}
	for machine in (config_dir() / "workspaces").glob("*.yml"):
		found.add(machine.stem)
		for slug in (yaml.safe_load(machine.read_text()) or {}).get("repos", {}):
			found.update(slug.split("/"))
		for profile in (machine.parent / machine.stem).glob("*/config.yml"):
			found |= _profile_terms(profile)
	return {t for t in found if len(t) >= MIN_LEN}


def files(root: Path):
	for rel in SCANNED:
		path = root / rel
		if path.is_file():
			yield path
		elif path.is_dir():
			yield from (p for p in sorted(path.rglob("*")) if p.is_file() and p.suffix in SUFFIXES and not {"__pycache__", "node_modules"} & set(p.parts))


def hits(root: Path, words: set[str]) -> list[str]:
	if not words:
		return []
	pattern = re.compile("|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)), re.IGNORECASE)
	out = []
	for path in files(root):
		for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
			if match := pattern.search(line):
				out.append(f"{path.relative_to(root)}:{n}: names {match.group(0)!r}")
	return out


def main() -> int:
	root = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent)
	words = terms()
	found = hits(root, words)
	for line in found:
		print(line)
	print(f"purity: {len(words)} terms, {len(found)} hits", file=sys.stderr)
	return 1 if found else 0


if __name__ == "__main__":
	sys.exit(main())
