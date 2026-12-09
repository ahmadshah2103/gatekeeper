# Recording and grading findings

Each helper records its own findings with `record_finding`, and fixes and records again what it refuses. The tool's schema is the full field list. `title`, `trigger`, `failure`, `fix`, `missing_test` and `standard` are posted as written, so they hold no check IDs, finding numbers, payloads or tokens. The fields that carry judgment:

- `id`: `<PREFIX>-<n>`. Areas use `CODE`, `UX`, `ARCH`, `SEC`, `STRESS`, `G10` and `TLA`; tool candidates keep the prefix their tool gave (`GATE`, `SG`, `HYP`, `SCH`, `BOMB`); approach notes use `AP`, and only the master records those. Recording an ID again replaces it; that is how a repro, a fix, a drop or a duplicate link is added. After `ledger_merge` only the master changes a finding, with `amend_finding`.
- `title`: a short headline a stranger understands. Posted.
- `check`: check IDs, root cause first: inventory IDs (`C28`, `U17`), checklist IDs (`V1-5.4`), standing checks (`G01`), pitfall IDs (`PF-...`). A pitfall-cited finding must name a diff line.
- `owning_area`: the area that owns the root check, from `{profile.dir}/ownership.yml` when it exists. A problem outside your area is still recorded, under the right owner.
- `repo` and `location`: the file, line, end line, and whether the line is on the diff (else the nearest changed line).
- `severity`: `code` and, for anything users see, `ux`. Both when one root cause has both.
- `trigger` (who does what, in which state, with which data), `failure` (what breaks, which invariant or criterion), `fix` (a concrete change; for UI, the component or token from `{profile.app.ux.design_system}`).
- `missing_test`: `where`, `input`, `assert`. One concrete test, for example "provider returns 503, 503, 200; assert one row, status success, 3 attempts".
- `standard`: a link and the rule it states, whenever the finding rests on established practice.
- `verification`, `proven_at` (the full head SHA per repo the proof ran on), `proof` (files inside the run folder; a UX grade needs a screenshot or recording at the head).
- `ux_evidence`: three comparable apps and a rationale, for UX layout or flow proposals and taste points. `taste: true` marks a taste point; it goes out as a non-blocking question.
- `security`: kind, certainty, confidence, false-positive filter results, replay outcome, and the facts that set its cap (sensitive tier, removed control, broken invariant, lethal trifecta).
- `core_purpose`: the finding breaks the PR's stated core purpose, so a P2 blocks.
- `related`, `same_root_as`, `distinct_from`, `private_note` (never posted).

One root cause per finding: the same bug in sibling paths is one finding listing every location in its text. Prior findings re-checked come back recorded with `status: fixed` (with strong proof) or still open, with the new head in `proven_at`.

## Severity

Grade code (`P0` to `P3`) and UX (`U1` to `U3`) separately. UX friction is never folded into P3. A v1 profile adds `P4`, kept in the briefing and not posted, and a required issue type.

| Level | Meaning | Gate | Examples |
|---|---|---|---|
| **P0** | Critical bug, security hole, data loss, or broken core flow | Blocks merge | Privilege escalation, fail-open auth, a migration or rollback that loses data, broken build, confirmed cross-tenant read or write, a forged tool call that crosses the user's permissions, a committed secret |
| **P1** | Serious functional or contract bug in an important flow or edge case | Fix before release | An invite flow that changes an existing member's role, missing server-side validation, FE/BE contract mismatch, a retry charging twice, OAuth state or redirect flaw, retrieval returning documents the user cannot open, a race that lets two requests claim one slot, a control the PR removes from base, a control gap on a sensitive path, a lethal-trifecta design flaw |
| **P2** | Real defect, reliability risk, or missing safeguard with narrower impact | Fix soon | Partial or looping down migration, stale cache after self-update, N+1 query, missing regression test, undocumented `ponytail:` ceiling, outbound call with no timeout |
| **P3** | Minor cleanup or hygiene | Polish | Magic string, leftover formatting commit, stale comment, minor refactor |
| **U1** | Blocks a core task or causes destructive confusion | Blocks release | Missing or broken action button, a confirmation that deletes the wrong target, unreadable contrast, keyboard trap in a core flow |
| **U2** | Broken layout, wrong design-system component, or a serious usability or accessibility defect | Fix before release | Blank dropdown, text overflowing into other columns, no busy state so a double submit gets through, unlabeled control, a non-design-system table or button in a primary view, an error not linked to its field |
| **U3** | Noticeable friction or polish | Track and fix | Truncated helper text, focus not moving on the last wizard step, a hard-coded light background in dark mode, an imprecise description |

**Core-purpose rule.** A P2 that breaks the PR's stated core purpose (the ticket's main deliverable from AP01; for example, the headline metric of an observability PR counts the wrong unit) blocks like a P1. Set `core_purpose` and name the acceptance criterion it breaks.

`(B)` on a checklist item means the inventory flags it as able to block; it informs the grade, nothing more.

**What may be graded** is the tool's evidence gate: `verified_on_build` and `tested` allow any grade; `read` allows up to P1 or U2 and needs an exact line; `inferred` is an author question. Security caps follow certainty and kind (the security skill). Taste-based UX points whose answer depends on the user, frequency or context (density, grouping, layout preference, wording style) are non-blocking questions with the trade-off and the app evidence. Only objective UX failures block: a WCAG A or AA failure, a broken layout at a required viewport, a dead end, a destructive action without a guard, a broken state, a number shown wrong.

The merge verdict is `verdict`'s: no open P0 or U1, every P1, U2 and core-purpose P2 fixed and verified on the current head or accepted with a named ticket, every required area run, and on a non-trivial PR the core claim proven on the current head.
