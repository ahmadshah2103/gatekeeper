"""Each fixture app as a PR with planted bugs and the same PR done right, and what setup reads from each fixture.

fixtures/pairs/<fixture>/ holds one feature PR written twice, planted/ and clean/, laid over the fixture to make the
head. Its manifest names each planted bug, the tool that must flag it, and the check and line of its candidate. The
real tools run through the server on each head: every planted bug comes back, and the clean twin comes back empty.

fixtures/golden/<fixture>.yml holds the true value of every field the setup scan fills. A found value that differs is
wrong but confident, and there must be none. An inferred value that differs is a wrong guess, and there are none either.
"""

import difflib
import json
import re
import shutil
import sys
from pathlib import Path

import pytest
import yaml
from test_runners import RUN, SEMGREP, bare, checked_out, wrapper

from gatekeeper_tools import scan, semgrep_delta
from gatekeeper_tools.scan.facts import Status

FIXTURES = Path(__file__).parent / "fixtures"
PAIRS = sorted(p.name for p in (FIXTURES / "pairs").iterdir())
GOLDEN = sorted(p.stem for p in (FIXTURES / "golden").glob("*.yml"))
VENV = {".venv/bin/python": wrapper(sys.executable)}  # the route adapters that import the app run the test interpreter


def manifest(name: str) -> dict:
	return yaml.safe_load((FIXTURES / "pairs" / name / "manifest.yml").read_text())


def files(root: Path) -> dict[str, str]:
	return {p.relative_to(root).as_posix(): p.read_text() for p in sorted(root.rglob("*")) if p.is_file() and "__pycache__" not in p.parts}


def candidates(out: dict) -> set[tuple[str, str, int]]:
	assert out["ok"], out
	return {(c["check"][0], c["location"]["path"], c["location"]["line"]) for c in out["data"]["candidates"]}


@pytest.mark.parametrize("variant", ["planted", "clean"])
@pytest.mark.parametrize("name", PAIRS)
async def test_tools_flag_every_planted_bug_and_nothing_on_the_clean_twin(env, monkeypatch, name, variant):
	m = manifest(name)
	if "run_semgrep" in m["tools"] and not SEMGREP:
		pytest.skip("needs semgrep on PATH or GATEKEEPER_SEMGREP")
	base = files(FIXTURES / m["base"]) | VENV
	head = base | files(FIXTURES / "pairs" / name / variant)

	def configure(app):
		bare(app)
		app.update(m["app"])

	await checked_out(env, monkeypatch, base, head, configure)
	found = set()
	for tool in m["tools"]:
		found |= candidates(await env.call(tool, {"run": RUN, "repo": "acme/api"}))
	assert found == ({(b["check"], b["path"], b["line"]) for b in m["bugs"]} if variant == "planted" else set())


@pytest.mark.parametrize("name", PAIRS)
def test_the_twins_differ_only_in_the_planted_bugs(name):
	"""The same files, and one diff hunk per bug in the manifest."""
	planted, clean = (files(FIXTURES / "pairs" / name / v) for v in ("planted", "clean"))
	assert planted.keys() == clean.keys()
	hunks = [(path, op) for path in planted for op, *_ in difflib.SequenceMatcher(None, planted[path].splitlines(), clean[path].splitlines()).get_opcodes()
		if op != "equal"]
	assert len(hunks) == len(manifest(name)["bugs"]), hunks


def test_pitfall_lists_cite_only_rules_the_packs_hold():
	held = set(semgrep_delta.rules({"all": semgrep_delta.PACKS}))
	lists = sorted((FIXTURES.parents[2] / "reference" / "pitfalls" / "stacks").glob("*.md"))
	cited = {m for path in lists for m in re.findall(r"SG-RULE-([\w-]+)", path.read_text())}
	ids = [m for path in lists for m in re.findall(r"^\| (PF-[A-Z]+-\d+) \|", path.read_text(), re.MULTILINE)]
	assert cited and cited <= held, sorted(cited - held)
	assert len(ids) == len(set(ids)), ids


def filled(root: Path) -> dict[str, tuple[Status, object]]:
	result = scan.scan(root, "acme/api", None)
	assert result.errors == []
	return {f.field: (f.status, json.loads(json.dumps(f.value))) for f in result.facts if f.status is not Status.ask}


@pytest.mark.parametrize("fixture", GOLDEN)
def test_setup_scan_reads_each_fixture_with_no_wrong_but_confident_field(tmp_path, fixture):
	golden = yaml.safe_load((FIXTURES / "golden" / f"{fixture}.yml").read_text())
	roots = [FIXTURES / fixture]
	for variant in ("planted", "clean") if (FIXTURES / "pairs" / fixture).is_dir() else ():
		roots.append(tmp_path / variant)
		shutil.copytree(FIXTURES / fixture, roots[-1])
		shutil.copytree(FIXTURES / "pairs" / fixture / variant, roots[-1], dirs_exist_ok=True)
	for root in roots:
		got = filled(root)
		wrong = {field: (value, golden.get(field, "<not in the golden>")) for field, (_, value) in got.items() if golden.get(field) != value}
		confident = {field: pair for field, pair in wrong.items() if got[field][0] is Status.found}
		assert confident == {}, f"{root.name}: wrong but confident (scan, golden)"
		assert wrong == {}, f"{root.name}: wrong guesses (scan, golden)"
		assert golden.keys() <= got.keys(), f"{root.name}: asked, though the golden has a value: {sorted(golden.keys() - got.keys())}"
