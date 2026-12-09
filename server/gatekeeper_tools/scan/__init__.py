"""Setup scanners: each reads one kind of fact from a repo checkout, and GitHub where it must, and never runs the repo.

`scan` runs them all in order. A scanner that fails records its error and the others still run.
"""

from collections.abc import Callable
from pathlib import Path

from gatekeeper_tools.github import GitHub
from gatekeeper_tools.scan import auth, build, ci, profile, services, stack
from gatekeeper_tools.scan.checkout import Checkout
from gatekeeper_tools.scan.facts import Fact, ScannerError, ScanResult

SCANNERS: dict[str, Callable[[Checkout, GitHub | None], list[Fact]]] = {
	"repos": stack.repos,
	"languages": stack.languages,
	"build": build.scan,
	"services": services.scan,
	"auth": auth.auth,
	"roles": auth.roles,
	"gates": auth.gates,
	"ci": ci.checks,
	"branch_rules": ci.branch_rules,
	"sensitive": profile.sensitive,
	"ux": profile.ux,
	"tools": profile.tools,
}


def scan(root: Path, slug: str, gh: GitHub | None, head: str | None = None) -> ScanResult:
	co = Checkout(root, slug)
	facts: list[Fact] = []
	errors: list[ScannerError] = []
	for name, scanner in SCANNERS.items():
		try:
			facts += scanner(co, gh)
		except Exception as exc:  # noqa: BLE001 - one scanner's failure on an unknown repo must not hide the others' facts
			errors.append(ScannerError(scanner=name, reason=f"{type(exc).__name__}: {exc}"[:300]))
	return ScanResult(repo=slug, path=str(co.root), head=head, facts=facts, errors=errors)
