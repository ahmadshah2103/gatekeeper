"""Fail when the generic core names a workspace.

The terms come from outside the repo, so the repo never has to name what it must not name:
- every workspace configured on this machine: its name, repo owners and names, profile short names of five or more
  characters, and the domains of its actor logins;
- GATEKEEPER_PURITY_TERMS, a comma-separated list, for CI where no workspace is configured.

It scans every text file git tracks, tests, hooks and scripts included; outside a git checkout, every text file under
the root. Usage: python scripts/purity_lint.py [repo root]. Exits 1 and prints file:line for each hit.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

SKIPPED_DIRS = {".git", "__pycache__", "node_modules", ".venv", ".pytest_cache", ".ruff_cache"}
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
	done = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=False)
	if done.returncode == 0 and (root / ".git").exists():
		paths = [root / rel for rel in done.stdout.decode().split("\0") if rel]
	else:
		paths = [p for p in sorted(root.rglob("*")) if not SKIPPED_DIRS & set(p.relative_to(root).parts)]
	for path in paths:
		if path.is_file() and b"\0" not in path.read_bytes()[:8192]:
			yield path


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
