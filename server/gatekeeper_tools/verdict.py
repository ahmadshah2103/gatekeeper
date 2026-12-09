"""The merge verdict (design plan §8.5): a pure function of the merged ledger, per PR and for the pair."""

from enum import StrEnum

from pydantic import BaseModel

from gatekeeper_tools.findings import SeverityProfile
from gatekeeper_tools.ledger import LedgerRow

READY = "Ready to merge"
CHANGES = "Changes needed (do not merge)"


class AreaStatus(StrEnum):
	ran = "ran"
	not_reviewed = "not_reviewed"
	pending = "pending"


class ClaimStatus(StrEnum):
	proven = "proven"
	unproven = "unproven"
	disproven = "disproven"


class Verdict(BaseModel):
	verdict: str
	reasons: list[str]
	notes: list[str] = []


def verdict(
	rows: list[LedgerRow],
	profile: SeverityProfile,
	areas: dict[str, AreaStatus],
	claims: dict[str, ClaimStatus],
	trivial: set[str],
) -> Verdict:
	"""`claims` holds the core-claim status of each PR this verdict covers, keyed `owner/name#n`; `trivial` names
	the PRs that skip the claim."""
	open_ = [r for r in rows if r.kind == "finding" and r.status == "open"]
	reasons = []
	hard = [r.id for r in open_ if profile.hard(r.grade)]
	if hard:
		reasons.append(f"open {'/'.join(sorted(profile.hard_block, key=profile.rank.__getitem__))}: {', '.join(hard)}")
	for r in open_:
		if profile.blocks(r.grade, r.core_purpose) and not r.accepted_ticket:
			reasons.append(f"{r.id} unaddressed")
	not_run = [name for name, status in areas.items() if status is not AreaStatus.ran]
	if not_run:
		reasons.append(f"required area not reviewed: {', '.join(not_run)}")
	reasons += [f"core claim {claim}: {key}" for key, claim in claims.items() if key not in trivial and claim is not ClaimStatus.proven]
	return Verdict(verdict=CHANGES if reasons else READY, reasons=reasons)


def per_pr(
	rows: list[LedgerRow],
	prs: dict[str, str],
	profile: SeverityProfile,
	areas: dict[str, AreaStatus],
	claims: dict[str, ClaimStatus],
	trivial: set[str],
) -> tuple[dict[str, Verdict], Verdict]:
	"""One verdict per PR (keyed `owner/name#n`, `prs` maps each key to its repo) and one for the pair.

	A PR's verdict counts every row with a member in its repo. A PR that is ready while another PR of the run is not
	gets a note: it is ready only together with that one.
	"""
	each = {key: verdict([r for r in rows if repo in r.repos], profile, areas, {key: claims[key]}, trivial) for key, repo in prs.items()}
	blocked = [key for key, v in each.items() if v.verdict == CHANGES]
	for v in each.values():
		if v.verdict == READY and blocked:
			v.notes.append(f"Ready only together with {', '.join(blocked)}, which still has blockers.")
	return each, verdict(rows, profile, areas, claims, trivial)
