"""CI checks from the workflows, and branch rules from the rulesets API.

A check's name comes from its workflow job (with matrix values), so it is inferred, and which checks count as tests
is a judgment from the commands a job runs. Branch rules are GitHub's own answer, so they are found or asked.
"""

import re

from gatekeeper_tools.github import BranchRule, GitHub
from gatekeeper_tools.model import Refused
from gatekeeper_tools.scan.checkout import Checkout
from gatekeeper_tools.scan.facts import Evidence, Fact, Scanner
from gatekeeper_tools.scan.stack import base_branch
from gatekeeper_tools.scan.workflows import Job, jobs

CHECKS = Scanner("ci")
RULES = Scanner("branch_rules")
TEST_CMD = re.compile(
	r"\b(pytest|jest|vitest|playwright test|go test|cargo test|rspec|tox|nox|phpunit)\b|manage\.py test\b|(mvn|gradlew?) (test|verify)\b"
	r"|\b(pnpm|npm|yarn|bun)( run)? (test|e2e)\b"
)
DEPLOY_WORD = re.compile(r"deploy|release|publish|preview|pages|docker[-_ ]?push", re.IGNORECASE)


def _kind(job: Job) -> str:
	"""test, deploy or other, from the job's commands and its id."""
	if DEPLOY_WORD.search(job.id) or DEPLOY_WORD.search(" ".join(job.checks)):
		return "deploy"
	if any(TEST_CMD.search(s.cmd) for s in job.steps):
		return "test"
	return "other"


def checks(co: Checkout, gh: GitHub | None) -> list[Fact]:
	all_jobs = jobs(co)
	if not all_jobs:
		return [CHECKS.ask("ci.trust_checks", "No GitHub Actions workflows found. Which checks, if any, count as the tests CI trust relies on?", [[]])]
	by_kind: dict[str, list[tuple[str, Evidence]]] = {}
	for job in all_jobs:
		ev = co.ev(job.file, job.line)
		by_kind.setdefault(_kind(job), []).extend((name, ev) for name in job.checks)
	facts = []
	ran, api_ev = _ran(co, gh)
	tests = by_kind.get("test", [])
	if ran:
		tests = [(n, ev) for n, ev in tests if n in ran] or tests
		facts.append(CHECKS.found("ci.check_names", ran, [api_ev]))
	elif ran is not None:
		# A base branch with no check runs yet says nothing about which checks exist, so the workflows name them.
		named = [(n, ev) for pairs in by_kind.values() for n, ev in pairs]
		facts.append(CHECKS.inferred("ci.check_names", sorted({n for n, _ in named}), _uniq([ev for _, ev in named] + [api_ev])))
	if tests:
		facts.append(CHECKS.inferred("ci.trust_checks", sorted({n for n, _ in tests}), _uniq([ev for _, ev in tests] + ([api_ev] if ran else []))))
	else:
		names = sorted({n for pairs in by_kind.values() for n, _ in pairs})
		facts.append(CHECKS.ask("ci.trust_checks", "No job runs a test command. Which checks count as tests?", [names], _uniq([ev for p in by_kind.values() for _, ev in p])))
	if deploys := by_kind.get("deploy"):
		facts.append(CHECKS.inferred("ci.ignore", sorted({n for n, _ in deploys}), _uniq([ev for _, ev in deploys])))
	return facts


def _uniq(evidence: list[Evidence]) -> list[Evidence]:
	return list(dict.fromkeys(evidence))


def _ran(co: Checkout, gh: GitHub | None) -> tuple[list[str] | None, Evidence | None]:
	"""Check-run names on the base branch's head, when GitHub answers."""
	branch, _, _ = base_branch(co, gh)
	if gh is None or not branch:
		return None, None
	try:
		names = sorted({c.name for c in gh.check_runs(co.slug, branch)})
	except Refused:
		return None, None
	return names, Evidence(api=f"repos/{co.slug}/commits/{branch}/check-runs", text=f"{len(names)} check runs: {', '.join(names)[:160]}")


def branch_rules(co: Checkout, gh: GitHub | None) -> list[Fact]:
	fields = ("required_reviews", "dismiss_stale_reviews", "code_owner_review", "required_checks", "merge_queue")
	branch, _, why = base_branch(co, gh)

	def ask_all(reason: str, evidence: list[Evidence] | None = None) -> list[Fact]:
		return [RULES.ask(f"branch_rules.{f}", f"Branch rules unread: {reason}. What does the base branch require?", [], evidence) for f in fields]

	if gh is None or not branch:
		return ask_all(why or "no base branch")
	api = f"repos/{co.slug}/rules/branches/{branch}"
	try:
		rules = gh.branch_rules(co.slug, branch)
		protected = gh.branch_protected(co.slug, branch) if not rules else False
	except Refused as exc:
		return ask_all(exc.refusal.reason, [Evidence(api=api, text=f"failed: {exc.refusal.reason[:160]}")])
	if protected:
		ev = Evidence(api=f"repos/{co.slug}/branches/{branch}", text="protected: true, and no ruleset applies (classic protection)")
		return ask_all("classic branch protection, which needs admin access to read", [ev])
	return [RULES.found(f"branch_rules.{f}", v, [ev]) for f, (v, ev) in _summarize(rules, api).items()]


def _summarize(rules: list[BranchRule], api: str) -> dict[str, tuple[object, Evidence]]:
	"""The strictest value of each rule across rulesets, as GitHub applies them, with the rule that set it."""

	def ev(rule_type: str, detail: str) -> Evidence:
		return Evidence(api=api, text=f"{rule_type}: {detail}" if rules else "no ruleset applies to the branch")

	prs = [r for r in rules if r.type == "pull_request"]
	checks = [c["context"] for r in rules if r.type == "required_status_checks" for c in r.parameters.get("required_status_checks", [])]
	reviews = max((int(r.parameters.get("required_approving_review_count", 0)) for r in prs), default=0)
	return {
		"required_reviews": (reviews, ev("pull_request", f"required_approving_review_count={reviews}")),
		"dismiss_stale_reviews": (any(r.parameters.get("dismiss_stale_reviews_on_push") for r in prs), ev("pull_request", "dismiss_stale_reviews_on_push")),
		"code_owner_review": (any(r.parameters.get("require_code_owner_review") for r in prs), ev("pull_request", "require_code_owner_review")),
		"required_checks": (sorted(set(checks)), ev("required_status_checks", ", ".join(sorted(set(checks))) or "none")),
		"merge_queue": (any(r.type == "merge_queue" for r in rules), ev("merge_queue", "present" if any(r.type == "merge_queue" for r in rules) else "absent")),
	}
