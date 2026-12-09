# Re-review rounds

Round 1 is always the full path. From round 2, choose full or narrow before building, and write the choice and why in the briefing. Use narrow whenever the rules allow it; never pick full by habit. Narrow never lowers a check. It checks every place where the round-1 rule allows a new finding, plus every open finding, and skips only work whose inputs did not change.

The **last reviewed head** is the head of the latest round, posted or drafted. The **author delta** is what the author changed since then. The **base intake** is what the base brought in (merged or rebased commits).

| Class | Test | Mode |
|---|---|---|
| Same head | head equals the last reviewed head | No new round. Say so. |
| Merge-only | every PR-touched file has the same patch and blob, the file set is unchanged, the base moved | Narrow |
| Small push | author delta of at most 100 non-test lines and 8 non-test files per repo, and at most 200 lines and 16 files since the last full round | Narrow |
| Mixed | a small push plus base intake | Narrow |
| Anything else, or any doubt | an escalator trips, or the classification cannot be computed (force-push, truncated compare, a rebase whose hunks differ for reasons you cannot explain) | Full |

`head_check` classifies moves inside a run with these thresholds. Across rounds, compare the last reviewed head with the new head in the head worktree the same way.

**Escalators.** Any one makes the round full. Record each as yes or no.
- **E1** the author delta reaches a sensitive path at tier 1 or 2. Tier 3 stays narrow but runs code, architecture and security on the delta.
- **E2** the delta adds or changes a migration, model or schema, or the base intake makes migrations non-linear or fail forward with the PR's.
- **E3** the delta touches authentication, sessions, authorization, roles, permissions, billing, credits, usage, pricing or ledger code.
- **E4** the delta is over the size threshold.
- **E5** the delta adds an endpoint, persisted field or table, worker or job, agent tool, prompt or context assembly, dependency or lockfile change, workflow, container file, or config or env default.
- **E6** the design changed: a new module or mechanism, prior art replaced, or the acceptance criteria or the PR's stated claim changed.
- **E7** the base intake changes a file the PR also touches on a tier 1 or 2 sensitive path, or the merge resolution changed behavior you cannot explain from the hunks.
- **E8** an area was `not_reviewed` last round. It runs now over the whole PR.
- **E9** the person asks for a full round.

**A narrow round always does this:**
1. Every open finding and author question from the last round is re-verified on the new head. A fixed finding needs re-verification proof, recorded with `status: fixed`.
2. Helpers read every changed hunk in its whole file, run each checklist item the hunk can touch, and trace one level of callers of every changed function and of the functions it newly calls. They widen to 2 to 3 hops for a symbol with more than 10 call sites, or a shared helper, hook, component prop, type or schema. If that trace reaches a tier 1 or 2 sensitive path, the round becomes full.
3. Every pitfall item marked `not checked`, and every check named unverified last round, is checked now if the build can reach it. Pitfall selection runs again for the kinds of work in the delta.
4. Base intake: read the merged result of every file both the base intake and the PR touch, conflict hunks included, and check one level of callers and callees between base-brought and PR code. The build migrates the combined head forward on a fresh DB.
5. Standing checks on the new head: replay the last round's claim cases, redo G09 only where the delta touches telemetry, billing, auth, money or data integrity, replay the earlier G10 repros, and start a fresh G10 helper only when the delta touches code that makes, stores or shows a number.
6. Apply the areas table (step 4 of the skill) to the author delta plus the base intake. An area that reaches neither and owns no open finding is skipped, with the reason; you replay the stored proof of any open finding it owns.
7. Reuse the last `approach.md` with a short delta note, unless E5 or E6 tripped.
8. UX: changed routes in the delta get the full matrix, routes behind an open UX finding are re-verified, surveyed routes stay surveyed unless the delta touches them.

After a narrow round, add a **narrow-mode report** to the briefing: the class, minutes from round start to drafts, what ran and what was carried by reference with its SHA, and any finding later found outside the narrow scope with the trigger that would have caught it.
