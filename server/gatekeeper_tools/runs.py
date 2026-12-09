"""Run creation and head checkpoints."""

import re
from enum import StrEnum

from gatekeeper_tools import registry
from gatekeeper_tools.config import Workspace
from gatekeeper_tools.github import Compare, GitHub
from gatekeeper_tools.model import PrRef, PrState, Run

TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*$|_test\.[a-z]+$|\.(test|spec)\.[a-z]+$")
SMALL_LINES = 100
SMALL_FILES = 8


class Delta(StrEnum):
	same_head = "same_head"
	merge_only = "merge_only"
	small_push = "small_push"
	mixed = "mixed"
	full = "full"


def _slug(text: str, limit: int) -> str:
	return re.sub(r"[^a-z0-9]", "", text.lower())[:limit] or "x"


def base_key(workspace: Workspace, refs: list[PrRef]) -> str:
	parts = [f"{workspace.repo(r.repo).config.name.replace('_', '')}{r.number}" for r in refs]
	return "-".join([_slug(workspace.name, 20), *parts])


def create(github: GitHub, workspace: Workspace, refs: list[PrRef]) -> Run:
	key = base_key(workspace, refs)
	prs = [github.pr(ref) for ref in refs]
	return registry.create(workspace.name, key, prs)


def classify(github: GitHub, repo: str, compare: Compare) -> tuple[Delta, dict]:
	"""Size of a head move, by the rules of the design plan's re-review section."""
	if compare.status == "identical":
		return Delta.same_head, {}
	if compare.status != "ahead":
		return Delta.full, {"reason": f"new head is {compare.status} of the old one (force-push or rebase)"}
	merges = [c for c in compare.commits if c.parents > 1]
	own = [c for c in compare.commits if c.parents == 1]
	if not own:
		return Delta.merge_only, {"merges": len(merges)}
	files = compare.files if not merges else [f for c in own for f in github.commit_files(repo, c.sha)]
	product = [f for f in files if not TEST_PATH.search(f.path)]
	lines = sum(f.changes for f in product)
	count = len({f.path for f in product})
	stats = {"non_test_lines": lines, "non_test_files": count, "commits": len(own), "merges": len(merges)}
	if lines > SMALL_LINES or count > SMALL_FILES:
		return Delta.full, stats
	return (Delta.mixed if merges else Delta.small_push), stats


DELTA_ORDER = list(Delta)


def head_check(github: GitHub, run: Run) -> tuple[list[PrState], dict[str, dict], Delta, int]:
	now = [github.pr(PrRef(repo=p.repo, number=p.number)) for p in run.prs]
	per_pr: dict[str, dict] = {}
	worst = Delta.same_head
	for old, new in zip(run.prs, now, strict=True):
		if old.head_sha == new.head_sha:
			delta, stats = Delta.same_head, {}
		else:
			delta, stats = classify(github, old.repo, github.compare(old.repo, old.head_sha, new.head_sha))
		per_pr[f"{old.repo}#{old.number}"] = {
			"old_head": old.head_sha,
			"new_head": new.head_sha,
			"base_moved": old.base_sha != new.base_sha,
			"delta": delta,
			**stats,
		}
		worst = max(worst, delta, key=DELTA_ORDER.index)
	n = registry.checkpoint(run.id, now, per_pr)
	return now, per_pr, worst, n
