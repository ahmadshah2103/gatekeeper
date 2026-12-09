# Briefing template

Crisp, factual sentences. No praise, buzzwords or unverified guesses. Omit a line that does not apply.

```markdown
## Verdict: <Ready to merge | Changes needed (do not merge)> (from `verdict`, with its reasons)

### Approach verdict: <Keep | Adopt existing pattern | Something better | Ask author | Skipped: reason> (depth: <full | light>)
<Problem and goals in one line. Prior art with `repo path:line`. Alternatives table. Play-out results with proof paths. Rationale. ADR asked: yes or no.>

### Core claim: <proven | unproven | disproven | skipped: trivial>
<Unit. Claim. Each awkward case: expected, actual, proof path.>

### Established practice (or "not applicable")
- <source link>: <rule> -> <matches | gap: finding ID>

### Pitfall checklist (kinds: <kinds>; lists loaded: <files>; drafted new: <files or none>)
<Selected n. Found: PF-ID -> finding ID. Ruled out: n. Not checked: PF-ID, reason, area. Notes for hits with no diff line.>

**How could this number lie:** <numbers attacked; reproduced (IDs); dropped as not reproduced>
**Scope:** <PRs with head SHAs> | base <ref, stacked?> | ticket <id> | round <N> (run <run ID>)
**Round mode:** <full: round 1 or escalator | narrow: class> | author delta | cumulative since last full round | E1 to E9 yes or no | carried by reference (item, SHA) | not re-checked (what, why)
**Heads:** "do not push" sent <time> | checkpoints 1 to 5 <unchanged | moved at n: old to new, delta pass done> | drafts at <SHA>
**Machine:** <busy refusals and retries | none>
**Areas run:** <areas> | **Skipped:** <area: reason>
**Sensitive paths reached:** <path via file (tier n)> | none
**Test baseline:** head <CI trusted: run, SHA | full run result> | base <files and why> | new failures | pre-existing | flaky
**Coverage:** changed lines <x%> (<y%> with stress tests) | overall <base -> head> | not measured: reason
**UX coverage:** matrixed <routes and states> | surveyed, not matrixed <routes, roles, widths> | escalated <route: anomaly> | recordings | screenshots folder
**Stress tests:** <on: trigger | off> | counts | passed, failed (IDs) | skipped and why
**Tools:** one line each for gate check, Semgrep, Hypothesis, Schemathesis, TLA+ and Bombadil: on or off and why, what ran, candidates, replayed, real (IDs), and for TLA+ whether the negative run failed as it must
**Security:** surface | design check | attacker models exercised | findings by kind and certainty | replays confirmed, downgraded, rejected | tools not assessed and why

### Summary
<2 to 4 sentences: overall state, whether this round resolved earlier blockers, what still blocks.>

### Missed earlier (round 2+)
### Prior findings: fixed / still open (round 2+)
### New findings (from the merged ledger, highest first)
### Dropped or downgraded (with the reason each)
### Questions for the author
### Pre-existing test failures (not graded against this PR)
### Pre-existing security issues and escalations
### Related tickets now out of date
### Pitfall proposals (draft, not applied)
### Private notes (not posted)

Drafts follow. Post them from your GitHub account? Suggested event: <APPROVE | REQUEST_CHANGES | COMMENT>.
```
