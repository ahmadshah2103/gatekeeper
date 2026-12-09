# Discoverability count (P0-5)

Phase 0 asks what share of the workspace config fields a scanner can fill. The bar is 70 percent per repo. All three repos pass when `inferred` fields count, and none pass on `found` alone.

## Method

The field list is every key in the design plan's §7.2 and §7.3 examples, plus `pitfalls` and `ownership` from §5.3. Four keys are left out because they are constants or plugin defaults: `version`, `status_defaults`, `branch_rules.own_pr_request_changes`, and `models.default`. Shared fields apply to every repo. Backend fields apply to a backend, and frontend fields apply to a frontend. The public fixture has both a backend and a frontend, so it gets both sets.

Each field got one verdict from a reading of a shallow clone and the GitHub API on 8 Dec 2026:

- `found`: a file or an API call gives the value, and the private notes name it.
- `inferred`: a scanner can propose a value, and a person confirms it.
- `ask`: only a person knows the value.

These verdicts come from one reader, not from a scanner run. Phase 3 scanners can land lower.

## Counts

| Repo | Fields | found | inferred | ask | found + inferred | found only |
|---|---|---|---|---|---|---|
| Workspace A backend | 44 | 20 | 19 | 5 | 89% | 45% |
| Workspace A frontend | 33 | 19 | 11 | 3 | 91% | 58% |
| Public fixture | 51 | 25 | 23 | 3 | 94% | 49% |

The fixture scores highest because it has no plan gates and no tenants. Five of its 23 `inferred` values are "none, confirm", such as "no free-plan actor".

## Fields that need a question

`severity.profile` is the only field that is `ask` in all three repos. The plan already makes v2 the default, so it can become a default instead of a question.

Other fields are `ask` wherever they apply:

- Every UI needs `ux.reference_apps` and `ux.viewports`. The Playwright viewports in the repos differ from the confirmed set, so a guess there is wrong, not only unconfirmed.
- A backend with plan gates needs `actors.free_actor`, `gates.control`, and `db.probes`. The §5.3 rule is to never default these.
- A backend needs the machine `dev_password_file` path unless the repo commits a dev password.

## What this means for the Phase 3 interview

Workspace A has 7 distinct `ask` fields across its two repos, or 6 if severity becomes a default. That fits the §5.1 target of 10 questions or fewer.

The 30 `inferred` values are the larger cost. They cannot all be questions. Show them on the one confirm screen per repo that §5.4 describes. Ask about the four that change what a check does: `gates.classes`, `actors.roles`, `scratch.env_set`, and `ci.trust_checks`. Six asks and four inferred questions make two batches of five.

The `found`-only share is 45 to 58 percent. If the Phase 0 bar means `found` only, Phase 3 gets re-planned around a longer confirm step.

## Gaps in the plan's field list

- Several §7.3 example values disagree with the repo: the health path, a database extension, three gate dependency names, the vendor keys to blank, and an install flag. A scanner reads the right values. The example is out of date.
- `role` has no value for a repo that holds a backend and a frontend, and `app_dir` holds one directory.
- A frontend needs its paired backend's origin and a shared signing secret at start. No substitution names the paired backend's port.
- `build` has no pre-build step, and `build.start` holds one process. Workspace A needs both a pre-build step and a second worker process.
- `auth.login` has no content type. The fixture logs in with a form body.
- An inactive user gets 400 in the fixture. The generic `actors.expect.suspended: 403` default would be wrong there.
- Branch rules come from the rulesets API, which needs only pull access. The classic protection endpoint returns 404 on all three repos.
- No repo has a CODEOWNERS file, so the sensitive-file and pairing scanners cannot depend on one. Shared branch names pair workspace A: 39 of 62 ticket branches exist in both repos.

Private detail, one table per repo: `gatekeeper-handoff/notes/discoverability.md`.
