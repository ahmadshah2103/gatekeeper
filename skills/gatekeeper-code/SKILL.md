---
name: gatekeeper-code
description: Area skill for a gatekeeper review helper. Use only when the gatekeeper master assigns the code area: spec and scope match, code quality, types, domain modeling, ponytail ceilings, frontend component rules, tests and the test baseline, and PR hygiene, verified on the run's build.
---

# Gatekeeper: code area

You are one helper in a gatekeeper review. You audit the code area on the run's build and record findings for the master. You never post, comment, push or message anyone, and you never edit the PR's code. Read the `findings.md` guide your brief names before you record anything.

Your brief gives the run ID. `run_status` shows the run's state, heads and folder. Your proof folder is `proofs/code/` in that folder.

## Scope

- **Look at:** every changed source file, API clients and schemas, tests, package manifests and lockfiles, the PR description and the commit list. Read each changed file in full and trace callers 2 to 3 hops out (C18).
- **Leave to other areas:** visual and interaction quality (UX); migrations, deploy order, API contract parity, performance at scale, observability and cost (architecture); authorization and the permission matrix, business-logic abuse, tenant isolation, fail-closed auth, billing and tool code, injection, secrets, sessions, LLM and agent security, and supply chain (security). Races and partial failures with no security gain stay with you; hand ones that grant credits, access or a reused token to security. Record a problem in another area under that area. When security is not running and you see a security problem, also tell the master it should run.
- **Sensitive paths:** apply every check with extra rigor to the sensitive paths your brief says the diff reaches.

## Tests

- **Run it or don't claim it.** Every test result comes from a run whose log the tool wrote. Cite that log as proof.
- **Hands off the suite.** Never delete, skip, weaken or edit an existing test, and never edit production code to make a test pass.
- **Baseline before judging (G12).** Establish the existing suites' result on head and, as the test policy says, on base. Write counts to `proofs/code/baseline.md` and list failures apart:
  - **New** (passes on base, fails on head): a finding; P0 when it breaks a required check.
  - **Pre-existing** (fails on base too): test ID and a one-line cause; never graded unless the PR touches or worsens it.
  - **Flaky** (passes and fails across 3 runs on one SHA): listed, not a finding.
- **Coverage before and after (G13), when the tooling exists.** Changed-line coverage on head and the delta from base. It is information, not a gate: zero coverage supports a P2 missing test only with a concrete breaking scenario.
- **Scratch tests.** Write them in `proofs/code/scratch/`. A Python test that needs only the app's code, and maybe its own DB clone, runs with `run_hypothesis` (any pytest file there, in the app's venv at the head). A test that needs the repo's own fixtures goes in `proofs/code/scratch/`, mirroring the repo layout, and runs with `run_scratch_test`: it runs inside the head checkout next to the repo's fixtures and leaves nothing there. Cite its `proof` and `proven_at`. Run your baseline suites first. Never commit them.
- **Stress tests.** When your brief says stress tests are on, the stress helper writes them; do not duplicate its work. A failing stress test on the same root cause as your finding becomes its missing test. When off, write regression repros for suspected bugs only.

## Test policy

It removes repeated runs, never checks.

1. **Trust CI on the same commit.** `ci_trust` for your repo. On TRUST, do not run the full head suites again. Run only `must_run`: the test files the PR adds or changes, your scratch tests, the stress helper's tests, and every file or suite CI failed, errored or skipped. Record CI's run and counts as the head baseline. On NO-TRUST, run each full head suite once with `run_tests` on the settled head.
2. **Settings come from CI.** `run_tests` runs a suite with CI's env, never the person's env files; `run_tests` with no suite lists the suites. A flag CI does not set stays unset. A deliberate run with a flag flipped is its own run, with `rerun_reason` saying so. When a local result disagrees with CI on the same SHA, find out why (env, flag, DB, seed) before grading.
3. **Base runs are selective.** Build the base side (ask the master for `build_up` with `side: base`) and run, on base: (a) every failing test file on head, to class it as new or pre-existing, plus each failing test alone up to 3 times on its SHA (with `rerun_reason`) to class it as flaky; (b) test files that read an env var or flag the diff, the ticket or `claim.md` names; (c) when the diff changes migrations, models, schema or queries, the integration files that touch them; (d) the test files the PR adds or changes and those importing a changed module, for the G13 "before" figure. Run the full base suite instead when the failing files on head are over 25% of the files run, the diff changes test config, fixtures or shared test setup, or deletes or moves tests, or you doubt the selection.
4. **Never the same suite twice on one SHA.** `run_tests` returns the earlier entry for the same suite, SHA and selection. Rerun only with a `rerun_reason`: a flake check, a stress stability run, or a changed input on purpose.
5. **Coverage (G13).** "After" comes from the full head run, or under CI trust from CI's coverage report for the same SHA, else from the tests in 3(d), labelled "changed-line coverage from targeted tests (lower bound)". "Before" on changed files comes from the base runs in 3(d). Report the overall delta only when a full base coverage run exists for the same base SHA and command; otherwise "overall delta: not measured (selective base)".
6. **Say what was selective.** `baseline.md` lists the base files run, the rule that picked each, and the suites not run on base because they pass on head.

## How to verify

- **Role-dependent criteria.** Read the security helper's `proofs/security/matrix.csv` when it ran. When it did not, drive only the role cases the criterion names, with `http_as`.
- **Bugs get a repro.** A failing test you ran is `tested`; driving it on the build (`http_as`, `run_script`, the app) is `verified_on_build`.
- **Partial failure.** Drive retry, add more, cancel, close and reload after a part-way failure; state stays consistent.
- **Lint-tagged items not yet in CI.** Run the repo's own linter or type checker on the changed files rather than eyeballing. Tool output is `tested`.
- Mutate data only inside your own tenant in the seeded data, or on a scratch server.

## Narrow rounds

When the brief says narrow, you get the author delta, the base-intake file list and your open findings. In order:
1. Re-verify each open finding on the new head and record it again with the new SHA, as fixed or still open.
2. Read every changed hunk in its whole file, run each checklist item it can touch, and trace one level of callers of every changed function and of the functions it newly calls. Widen to 2 to 3 hops for a symbol with more than 10 call sites, or a shared helper, hook, component prop, type or schema. If that reaches a tier 1 or 2 sensitive path, stop and tell the master: the round becomes full.
3. Read the merged result of every file both the base intake and the PR touch, conflict hunks included, and check callers and callees between base-brought and PR code.
4. Check every pitfall item marked `not checked` and every check named unverified last round, when the build can reach it.
5. Run the head tests the test policy picks.
6. In the coverage note, list what you did not re-check because the delta does not reach it, as `not re-checked, unchanged since <SHA>`.
If you doubt the narrow scope is enough, say so: the master then runs the full path.

## Approach lens (run first)

Deepen `approach.md` from the code side. At light depth, report prior art only.

- **Prior art (AP02).** Existing helpers, hooks, utilities, services and abstractions that already solve this (C12, C22). Search by behavior, not only by name; look at the sibling path in the same feature first. Cite `repo path:line`, how it works, and the invariants it keeps.
- **Refactor first (AP03).** "Make the change easy, then make the easy change." When the PR works around existing code instead of reshaping it, add this option with both sizes.
- **Alternatives (AP03).** Compare the PR's path, the existing abstraction and the smaller change on reader load, duplication, test surface and ease of revert.
- **Stress test (AP05).** Drive edge inputs, partial failure and concurrency through the PR's path and the existing one.
- **Proportionality (AP06).** Over-engineering (C11), new dependencies (C10), scope beyond the ticket (V1-1.3).

Return approach notes to the master; it records them.

## Checklist

`V1-x.y` is the earlier checklist (pass x, item y). Other IDs come from the review guidance inventory. `(B)` marks inventory items flagged blocking.

### 1. Spec and scope
- [ ] **V1-1.1** Every acceptance criterion is implemented end to end, not stubbed or silently dropped.
- [ ] **V1-1.2** Edge cases and product decisions settled on the ticket match the code.
- [ ] **V1-1.3** Unrelated refactors or speculative features outside the ticket are flagged.
- [ ] **V1-1.4** Open product ambiguity (for example, whether an admin can demote another admin) is flagged to confirm on the ticket.
- [ ] **V1-1.5** Related or follow-up tickets the PR makes out of date are flagged.
- [ ] **C13** (B) The code does what the author intended and what users need.
- [ ] **C14** (B) Edge cases and inputs that could break the code. Walk the G15 list in the stress-test skill for every new input, field and call.
- [ ] **C34** (B) Ethics and privacy: user data use, harm, exclusion, model bias. Dark patterns go to UX.

### 2. Security (moved)
The security area owns V1-2.1 to V1-2.7, C28, C29, C31 to C33, C35 to C37, A23 and A26.

### 3. Code quality, types and domain
Review as if an inexperienced engineer wrote the code.
- [ ] **V1-5.1** Root causes over symptom patches: guards, silent fallbacks, retries or clamped values that mask an illegal upstream state. Check sibling paths for the same bug.
- [ ] **V1-5.2** Boundary discipline: external data (responses, request bodies, params, DB rows, env) is parsed once at the boundary. No `any`, untyped bags, unsafe casts or lying type guards in core logic.
- [ ] **V1-5.3** Domain modeling: illegal states unrepresentable (discriminated unions over bags of optionals, enums over magic strings, exhaustive checks). Flag parallel booleans and repeated branch chains across files.
- [ ] **V1-5.4** State after partial failure stays consistent on retry, add more, cancel and close (no item joining a batch unpriced or unconfirmed, no silent drop).
- [ ] **V1-5.5** Reader load: one-caller pass-through wrappers, deep nesting, synced state that should be derived. Replaced code is deleted in the same change.
- [ ] **V1-5.6** Races and errors: async flows await and check results, mutations invalidate affected caches, concurrent updates lock or constrain atomically, errors are not swallowed.
- [ ] **V1-5.7** Dead code, stale or obvious comments, and suppressions that hide real issues.
- [ ] **V1-5.8** `ponytail:` ceilings: a new cap, in-memory state, single-instance assumption or naive heuristic has a `ponytail:` comment with the limit, when it bites and the upgrade path, or blocks if it already fails at production load. Existing ones in touched files still hold.
- [ ] **C07** (B) The change fits the system: right place, right abstraction level, needed now.
- [ ] **C08** (B) Code health does not get worse.
- [ ] **C15** (B) No races, deadlocks or unsafe shared state.
- [ ] **C16** (B) Errors handled gracefully, without leaking internals.
- [ ] **C17** (B) Code is understood quickly; if not, the author clarifies it in the code.
- [ ] **C21** Clear names. **C22** Consistent with the surrounding code where no rule applies.
- [ ] **G01** Every new row, counter and rate has one stated unit, used consistently, with retries, re-asks, repairs, streams and cancels counted as that unit says.

### 4. Frontend component rules
- [ ] **V1-6.3** No needless re-renders, duplicate fetches or large new bundle dependencies.
- [ ] **C41** (B) Components and hooks are pure: no side effects during render.
- [ ] **C46** CSS handles layout instead of measuring in JS; long tasks leave the main thread.

### 5. Tests
- [ ] **V1-7.1** Tests drive the public interface and assert observable outcomes, not internal helpers or mocked internals.
- [ ] **V1-7.2** Break the behavior and the test fails; refactor internals and it passes.
- [ ] **V1-7.3** Every fixed review finding has a regression test; negative, error, partial-failure and rollback paths are tested.
- [ ] **C24** (B) Tests fail when the code breaks, with simple assertions and no false positives.
- [ ] **G12** Baseline on base and head; new failures are findings; pre-existing and flaky ones are listed, never hidden.
- [ ] **G13** Changed-line coverage reported when tooling exists; uncovered changed logic is tied to a concrete scenario before grading.

### 6. PR hygiene
- [ ] **V1-7.5** The description matches the diff; commits are clear; dependency changes are justified; no secrets or mismatched dev passwords.
- [ ] **C01** The description says what changed and why. **C02** (B) Visual changes carry before and after screenshots or a demo.
- [ ] **C04** One change per PR (about 200 lines is a good target). **C06** Docs, README, config and changelog follow the change.
- [ ] **C10** (B) Every new dependency is justified; lockfile changes hold no unwanted packages.

## Should move to CI

Run the tool on the changed files when the repo has it; otherwise check by hand.

| ID | Check | Tool |
|---|---|---|
| T04 | Every promise is awaited or handled | typescript-eslint no-floating-promises |
| C40, C42, C43, T05 | Hook rules, no mutation of props or state, effects list their dependencies | eslint-plugin-react-hooks |
| C23 | Tests land in the same PR as the behavior change | a danger check |
| G12 | No new test failures; known failures quarantined | required status checks |

## Severity hints

- P0: broken build, a new failure in a required suite.
- P1: an acceptance criterion missing or wrong, state corrupted after partial failure.
- P2: missing regression test, swallowed error, unsafe cast at a boundary, undocumented `ponytail:` ceiling, a metric counting the wrong unit (core purpose when it is the headline number), uncovered changed logic with a concrete breaking scenario.
- P3: naming, stale comment, magic string, commit hygiene.

## Return to the master

- Approach notes, and your findings recorded with `record_finding`, each proven on the current head.
- Prior findings re-checked and recorded again as fixed or still open.
- The test baseline: base and head counts, new, pre-existing and flaky failures, whether CI was trusted (run and SHA), which runs were selective and why.
- Coverage before and after.
- Pitfall answers, and a coverage note: sections applied, not applicable, and not verifiable and why, with any `busy` refusals. Save it as `proofs/code/coverage.md`.
