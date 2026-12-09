"""Semgrep on the files a PR changes, with the generic, adapter and workspace rule layers, reporting only hits new against base.

A hit's fingerprint is its rule, path and the matched line's text, so a line that only moved is not new. The same files
are scanned on the base checkout. When no layer has a rule for the changed files' languages, the tool says "no rules"
instead of "0 findings".
"""

import json
import os
import subprocess
from pathlib import Path

import yaml

from gatekeeper_tools import artifacts, build, fence, procenv, runners
from gatekeeper_tools.findings import SecKind
from gatekeeper_tools.model import Artifact, RefusalCode, Refused, Run

PACKS = Path(__file__).parent / "data" / "semgrep"
LANGUAGES = {
	".py": "python", ".pyi": "python", ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".ts": "typescript",
	".tsx": "typescript", ".go": "go", ".rb": "ruby", ".java": "java", ".kt": "kotlin", ".php": "php", ".rs": "rust", ".cs": "csharp",
}
ANY_FILE = {"generic", "regex"}
TIMEOUT = 600


def layers(a: build.AppRef) -> dict[str, Path]:
	"""Rule folders that hold at least one rule file: the plugin's generic pack, a pack per adapter, then the workspace's."""
	found = {"generic": PACKS / "generic", **{f"adapter {x}": PACKS / x for x in a.cfg.adapters}, "workspace": a.profile.profile_dir / "semgrep"}
	return {name: path for name, path in found.items() if path.is_dir() and any(path.rglob("*.y*ml"))}


def rules(packs: dict[str, Path]) -> dict[str, tuple[str, set[str]]]:
	"""Rule id to its layer and languages."""
	found = {}
	for name, folder in packs.items():
		for path in sorted(folder.rglob("*.y*ml")):
			try:
				doc = yaml.safe_load(path.read_text()) or {}
			except yaml.YAMLError as exc:
				raise Refused(RefusalCode.bad_config, f"semgrep rules {path} are not valid YAML: {exc}") from exc
			for rule in doc.get("rules", []):
				found.setdefault(rule["id"], (name, {lang.lower() for lang in rule.get("languages", [])}))
	return found


def covered(path: str, languages: set[str]) -> bool:
	return bool(languages & ANY_FILE) or LANGUAGES.get(Path(path).suffix.lower()) in languages


def scan(semgrep: Path, tree: Path, files: list[str], packs: dict[str, Path], out: Path) -> list[dict]:
	"""Hits on files (relative to tree), each with the matched line's text and its fingerprint."""
	files = [f for f in files if (tree / f).is_file()]
	if not files:
		out.write_text(json.dumps({"results": [], "errors": []}))
		return []
	cmd = [str(semgrep), "scan", "--metrics=off", "--disable-version-check", "--quiet", "--json", "--output", str(out),
		*(f"--config={p}" for p in packs.values()), "--", *files]
	env = {k: os.environ[k] for k in procenv.BASE_KEYS if k in os.environ} | fence.NO_EGRESS | {"SEMGREP_SEND_METRICS": "off"}
	try:
		proc = subprocess.run(cmd, cwd=tree, env=env, capture_output=True, text=True, timeout=TIMEOUT, check=False)
	except subprocess.TimeoutExpired as exc:
		raise Refused(RefusalCode.command_failed, f"semgrep ran past {TIMEOUT} s on {len(files)} file(s) in {tree}") from exc
	if proc.returncode not in (0, 1) or not out.is_file():
		raise Refused(RefusalCode.command_failed, f"semgrep exited {proc.returncode} in {tree}: {proc.stderr.strip()[-600:]}")
	rows, text = [], {}
	for hit in json.loads(out.read_text())["results"]:
		path = os.path.normpath(hit["path"])
		if path not in text:
			text[path] = (tree / path).read_text(errors="replace").splitlines()
		line = hit["start"]["line"]
		matched = text[path][line - 1].strip() if 0 < line <= len(text[path]) else ""
		rule = hit["check_id"].rsplit(".", 1)[-1]
		extra = hit.get("extra", {})
		rows.append({"rule": rule, "path": path, "line": line, "text": matched, "message": " ".join(extra.get("message", "").split()),
			"metadata": extra.get("metadata", {}), "fp": f"{rule}|{path}|{' '.join(matched.split())}"})
	return rows


def delta(run: Run, a: build.AppRef, semgrep: Path) -> tuple[dict, list[Artifact], list[dict]]:
	tree = runners.head_tree(run, a)
	head, base = build.sha_of(run, a.slug, "head"), build.sha_of(run, a.slug, "base")
	packs = layers(a)
	if not packs:
		raise Refused(RefusalCode.no_rules, f"no Semgrep rules for {a.short}.{a.name}: no generic, adapter or workspace pack holds a rule file")
	known = rules(packs)
	languages = set().union(*(langs for _, langs in known.values()))
	added = runners.added_lines(tree, base, head)
	app_dir = Path(a.cfg.dir)
	changed = sorted(p for p in added if app_dir == Path(".") or Path(p).is_relative_to(app_dir))
	files = [p for p in changed if covered(p, languages)]
	if changed and not files:
		raise Refused(RefusalCode.no_rules, f"no rule in {sorted(packs)} reads the changed files ({', '.join(changed[:8])}); "
			f"rules cover {sorted(languages)}. Add a workspace pack under {a.profile.profile_dir / 'semgrep'}.")
	out = runners.folder(run, "semgrep", f"{a.short}.{a.name}")
	head_rows = scan(semgrep, tree, files, packs, out / "head.raw.json")
	base_rows = scan(semgrep, runners.base_tree(run, a), files, packs, out / "base.raw.json")
	seen = {r["fp"] for r in base_rows}
	new = [r for r in head_rows if r["fp"] not in seen]
	arts = [artifacts.write(out / "new.json", json.dumps(new, indent=1), [])]
	groups: dict[tuple[str, str], list[dict]] = {}
	for r in new:
		groups.setdefault((r["rule"], r["path"]), []).append(r)
	ids = runners.ids(run, "SG", [f"{rule}|{path}" for rule, path in groups])
	proof = [{"path": runners.rel(run, Path(arts[0].path))}]
	found = [candidate(a, ids[f"{rule}|{path}"], known.get(rule, ("unknown", set()))[0], hits, added.get(path, set()), head, proof)
		for (rule, path), hits in sorted(groups.items())]
	data = {
		"layers": {name: str(path) for name, path in packs.items()}, "files": files, "skipped": [p for p in changed if p not in files],
		"head_hits": len(head_rows), "base_hits": len(base_rows), "new_hits": len(new),
	}
	return data, arts, found


def candidate(a: build.AppRef, id: str, layer: str, hits: list[dict], added: set[int], head: str, proof: list[dict]) -> dict:
	first, meta = hits[0], hits[0]["metadata"]
	security = meta.get("category", "security") == "security"
	kind = meta.get("kind") if meta.get("kind") in SecKind.__members__ else SecKind.vulnerability
	return runners.candidate(**{
		"id": id,
		"title": f"{first['rule']} at {first['path']}:{first['line']}",
		"check": [f"SG-RULE-{first['rule']}"],
		"owning_area": "security" if security else "code",
		"repo": a.slug,
		"location": {"path": first["path"], "line": first["line"], "on_diff": first["line"] in added},
		"severity": {"code": "P2"},
		"trigger": f"a static match from the {layer} layer, new against base: " + "; ".join(f"line {h['line']} `{h['text'][:120]}`" for h in hits[:3]),
		"failure": first["message"] or f"rule {first['rule']} matched",
		"fix": "Change the matched code as the rule says, or record why this use is safe.",
		"missing_test": {"where": "the repo's tests for this module", "input": "the input that reaches the matched line",
			"assert": "the risky behaviour the rule names does not happen"},
		"verification": "read",
		"proven_at": {a.slug: head},
		"proof": proof,
		**({"security": {"kind": kind, "certainty": "traced", "confidence": 8}} if security else {}),
	})
