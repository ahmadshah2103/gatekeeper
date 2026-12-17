# Build plan

This file turns the design plan into units of work. The design plan lives outside the repo, in `gatekeeper-handoff/plan/gatekeeper-plugin-plan.md`, because it names a private workspace. Section numbers below (§4.4, §8) point into that file.

Each unit lands as one or more commits on its phase branch. A phase merges to `main` through one PR once its exit check passes. A unit is done only when every box under **Verify** is checked.

## Landing order and dependencies

| Unit | Depends on | Touches |
|---|---|---|
| P0-1 plugin skeleton | none | `.claude-plugin/`, `.cursor-plugin/`, `.mcp.json`, `mcp.json`, `skills/gatekeeper-hello/`, `server/` |
| P0-2 approval spike | P0-1 | `server/gatekeeper_tools/`, `server/tests/`, `docs/spike/approval.md` |
| P0-3 Postgres route | none | `docs/spike/postgres.md` |
| P0-4 agent generation | P0-1 | `agents.src.yml`, `agents/`, `cursor/agents/`, `scripts/gen_agents.py` |
| P0-5 discoverability count | none | `docs/spike/discoverability.md` (private detail stays in the handoff folder) |
| P1-1 run model | Phase 0 | `model.py`, `registry.py`, `runs.py`, `github.py`, `app.py`, `tools_runs.py` |
| P1-2 config and profile loader | P1-1 | `config.py`, `settings.py`, `examples/acme/` |
| P1-3 adapter interface and `fastapi` adapter | P1-2 | `server/gatekeeper_tools/adapters/`, `procenv.py`, `tools_adapters.py` |
| P1-4 DB, seed, health | P1-1, P1-2 | `services.py`, `db.py`, `health.py`, `tools_db.py` |
| P1-5 build and scratch servers | P1-3, P1-4 | `build.py`, `procs.py` |
| P1-6 `http_as`, `run_script`, secrets | P1-5 | `fence.py`, `secrets.py`, `tools_http.py` |
| P1-7 ledger, verdict, drafts | P1-1 | `ledger.py`, `verdict.py`, `draft.py` (runs alongside P1-2 to P1-6) |
| P1-8 teardown, gc, purity lint | P1-1 to P1-7 | `teardown.py`, `scripts/purity_lint.py` |
| P2-1 triggers, CI trust, tests | Phase 1 | `tools/triggers.py`, `tools/ci.py`, `tools/tests.py` |
| P2-2 TLC, Hypothesis, Semgrep, gate check | P2-1 | `tools/tlc.py`, `tools/hypothesis.py`, `tools/semgrep.py`, `tools/gate_check.py` |
| P2-3 Schemathesis, UX grid, Bombadil | P2-1 | `tools/schemathesis.py`, `tools/ux_grid.py`, `tools/bombadil.py` |
| P2-4 `post_review` | P1-7, P0-2 | `post.py` |
| P2-5 doctor and tool cache | P2-2, P2-3 | `doctor.py`, `toolcache.py`, `tools.lock.json` |
| P3-1 scanners | Phase 2 | `setup/scanners/` |
| P3-2 propose and interview | P3-1 | `setup/propose.py`, `skills/gatekeeper-setup/` |
| P3-3 validate (smoke run) | P3-2 | `setup/validate.py` |
| P3-4 drift and learning | P3-3 | `setup/drift.py`, `setup/learn.py` |
| P4-1 skills ported and slimmed | Phase 3 | `skills/`, `reference/` |
| P4-2 commands, agents, hooks | P4-1 | `commands/`, `agents/`, `hooks/` |
| P4-3 first workspace profile and corpus | P4-2 | outside the repo, plus `examples/` and `corpus/` manifests |
| P5-1 `django_drf`, `openapi_only`, `manual` adapters | Phase 4 | `adapters/builtin/` |
| P5-2 public fixtures and setup tests | P5-1 | `tests/fixtures/`, `corpus/` |
| P6-1 release | Phase 5 | container image, docs, licence |
| P7-1 CI mode (optional) | Phase 6 | `ci/` |

Units inside one phase run in the order listed, except P0-3 and P0-5, which have no dependencies and can run alongside P0-1.

## Decisions taken without asking

These follow the design plan's own proposals in §14. Any of them can change later.

- The first workspace profile lives outside its repos, under `~/.config/gatekeeper/`. Committing it to the workspace's repos is a team decision for later.
- The default severity profile for new workspaces is v2 (P0 to P3 and U1 to U3).
- Bombadil is off in the generic profile.
- Interview questions come in batches of up to five.
- No licence file until Phase 6.
- Agents use `inherit` for their model in both apps.

## Phase 0: spike

Exit: a tool that refuses without elicitation approval works in both apps on this Mac. The Postgres route is chosen. A written fact list for three repos shows what share of config fields scanners can find.

### P0-1 plugin skeleton

- [x] Change: one repo with `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `.cursor-plugin/plugin.json`, `.mcp.json`, `mcp.json`, one skill, and a `uv` MCP server with one `ping` tool.
- Verify
  - [x] Unit: `claude plugin validate --strict .` exits 0.
  - [x] Live, Claude Code: load with `--plugin-dir` and call `ping` through `claude -p`. Pass: the reply contains the server's version string.
  - [ ] Live, Cursor: `cursor-agent --plugin-dir` calls `ping`. Pass: the same version string. Blocked until `cursor-agent login`.

### P0-2 approval spike

- [x] Change: an `approve_probe` tool that sends an MCP elicitation showing a payload hash. It returns `approved` only when the person accepts, and refuses on decline, cancel, or no elicitation support. The tool also sets `_meta["anthropic/requiresUserInteraction"]`.
- Verify
  - [x] Unit: tests cover accept, decline, cancel, and a client without elicitation.
  - [ ] Live, Claude Code interactive: accept gives `approved`, decline gives a refusal. A person must run it, because it means answering a permission prompt.
  - [x] Live, Claude Code headless (`claude -p`): the tool refuses. It never approves.
  - [ ] Live, Cursor: record what happens in `cursor agent`, interactive and headless.

### P0-3 Postgres route

- [x] Change: a written comparison of the Homebrew route and the container route, in `docs/spike/postgres.md`. Decision: services come from the workspace's CI images.
- Verify
  - [x] Live: `CREATE EXTENSION postgis;` succeeds on the CI image. A workspace that needs another extension takes the image from its own CI.
  - [x] Perf: resident memory of the services at idle, measured with `docker stats` or `ps`. Fails above 1.5 GB on this 8 GB Mac.

### P0-4 agent generation

- [x] Change: `agents.src.yml` and `scripts/gen_agents.py`, which write `agents/*.md` for Claude Code and `cursor/agents/*.md` for Cursor.
- Verify
  - [x] Unit: running the generator twice gives no diff. The check script fails when a generated file was edited by hand.
  - [x] Live: `claude plugin validate --strict` accepts the Claude agents. `claude -p` lists all nine `gatekeeper:gk-*` agents.

### P0-5 discoverability count

- [x] Change: for two private workspace repos and one public fixture, list every config field from §7 and mark it as found by a scanner or needing a question.
- Verify
  - [x] The fact list exists and gives the share per repo. Pass for the phase: at least 70 percent found or inferred, since §5.4 confirms every inferred value. Result: 89, 91, and 94 percent. See `docs/spike/discoverability.md`.

## Phase 1: generic core

Exit: with a hand-written profile for the first workspace, a scripted run of one real backend PR and one real frontend PR builds, seeds, passes health, replays one known security finding through `http_as`, records it, computes the verdict "Changes needed", drafts the review, and tears down. Teardown leaves under 2 GB on disk, no leftover processes, and no leftover databases. The purity lint passes.

### Data shapes, fixed before any tool

All live in `server/gatekeeper_tools/model.py` as pydantic models. Every tool parses its inputs into these at the MCP boundary and trusts them inside.

| Type | Shape | Rule it enforces |
|---|---|---|
| `RunId` | `<workspace>-<repo><pr>[-<repo><pr>]-r<n>`, `[a-z0-9-]` | Parsed once; every path and name derives from it |
| `Sha` | 40 lowercase hex characters | No short SHAs anywhere a proof or finding is stored |
| `DbName` | `gk_<run8>_<suffix>`, `[a-z0-9_]` | Built only from a `Run`, so a name outside the prefix cannot be constructed |
| `RunState` | `created`, `prepped`, `built`, `healthy`, `helpers`, `merged`, `graded`, `drafted`, `approved`, `posted`, `torn_down` | One transition table; a tool names the states it accepts |
| `Run` | id, workspace, repos (name to PR, base SHA, head SHA, worktree), DB prefix, port range, state, folder | One row in the registry |
| `ProcRow` | run, kind, pgid, port, started at | Teardown kills by recorded pgid only |
| `ToolResult` | `ok`, `summary`, `artifacts` (path, sha256, bytes, preview), `refusal` (code, reason) | Every tool returns this; large output goes to a file |
| `Finding` | design plan §8.1 | The evidence gate in §8.2 is a validator on this model |
| `SeverityProfile` | design plan §8.4 | Labels map to ranks, so `verdict` never branches on a profile name |
| `WorkspaceConfig` | design plan §7, parsed from `.gatekeeper/config.yml` plus the machine file | Parsed once at `run_create` |
| `Adapter` | a `Protocol` with `capabilities` and one method per capability | A missing capability returns "unsupported", never a pass |

The registry is one SQLite file at `~/.cache/gatekeeper/registry.sqlite`, shared by every session on the machine. Writes go through one connection per call in a transaction, so two sessions never hold the same row.

### P1-1 run model

- [x] Change: `model.py` with the types above, `runs.py` (`run_create`, `head_check`), `registry.py`, machine lock, port allocation, and the state transition table.
- Verify
  - [x] Unit: through the MCP client, two `run_create` calls from two processes get disjoint port ranges and prefixes.
  - [x] Unit: a tool called in the wrong state refuses with `bad_state`. Checked in P1-4 with `health` on a `created` run.
  - [x] Live: `run_create` on a real open PR of the first workspace returns full head and base SHAs that match `gh pr view`.

### P1-2 config and profile loader

- [x] Change: `WorkspaceConfig` parsing, profile directory loading, `setup.lock.json` format, and a secret detector that refuses literal secrets in config. The schema also covers the gaps P0-5 found in the design plan's §7:
  - a repo that holds both a backend and a frontend, with one app directory per side
  - pre-build steps, and more than one start process (a web server plus a worker)
  - a substitution for the paired repo's run URL, so a frontend can reach its scratch backend
  - the login request's content type (JSON or form)
  - per-workspace expected status codes per actor, with no fixed default for suspended users
  - branch rules read from the rulesets API
- Verify
  - [x] Unit: the §7.2 example, rewritten in the new schema as `examples/acme/`, parses. A config with a literal token is refused, and the refusal names the key.
  - [x] Live: the hand-written first-workspace profile, kept outside its repos under `~/.config/gatekeeper/workspaces/`, parses with no warnings.

### P1-3 adapter interface and `fastapi` adapter

- [x] Change: `adapters/base.py`, entry-point loading, a contract-test kit every adapter must pass (`adapters/contract.py`), and the `fastapi` adapter ported from the earlier route-gate and server scripts. The adapter runs inside the app's own Python. `procenv.py` builds every command's env from committed example env files, placeholders for empty values (`fill_empty`), the machine env files, and `build.env`. Gate classes come from config as case-insensitive globs.
- Verify
  - [x] Unit: the contract kit passes for `fastapi` on a small FastAPI app in the test fixtures, and names each fault of a deliberately broken adapter.
  - [x] Live: `routes()` on a real FastAPI backend lists the same `/api` operations as the earlier route-gate script, with 0 differing gate sets. The contract passes on that backend.

### P1-4 DB, seed, health

- [x] Change: `db_build`, `db_migrate`, `db_dump`, `db_restore`, `db_clone`, `db_drop`, `seed`, and `health` with config probes. Services start from the config's CI images, per `docs/spike/postgres.md`.
  - Each container carries Docker labels for its run and gatekeeper home. `services.ensure` finds them again and `services.down` removes only them.
  - Containers take the first 10 ports of a run's block. Processes get the rest in P1-5.
  - Migrate and seed commands get `PG*` env plus `${RUN_DB}` and `${DB_URL}`. A run keeps one `${RUN_SECRET}` for its life.
  - Helpers get the role `gk_<run8>_ro`, with SELECT and BYPASSRLS only. It gets read access again after each step that can add tables.
  - Seed strategies are `command` (rung 1, or a profile script piped to psql), `sql`, and `none`. The `script` strategy is gone because `command` covers it. Rung 2, factories through an adapter, waits for an adapter with a `seed` capability.
  - Command logs in the run folder are now redacted once the command ends. P1-6 closed this.
- Verify
  - [x] Unit: restore onto a DB with an open connection names the holder and refuses, or forces only on a run-owned name. A drop outside the prefix cannot be expressed. Health fails when the helper role can write, and names the table. Runs on `postgres:17-alpine`, and the tests skip without Docker.
  - [x] Live: health on a real backend PR's head passes. The helper role sees every row of its largest table, and INSERT and UPDATE are both denied.
  - [x] Perf: on the emulated amd64 PostGIS image on this 8 GB Mac, migrate took 18 s for a schema of over a hundred tables. Seed took 2 s. Containers and DB create took 8 s with the images cached. That is the baseline, far under the 15-minute limit.

### P1-5 build and scratch servers

- [x] Change: `build_up`, `build_move`, `scratch_up`, `scratch_down`, and the process registry.
  - Builds use plugin-owned bare mirrors in `~/.cache/gatekeeper/mirrors/`, with one detached worktree per run side under the run folder. The person's clone is only an object source for the first mirror clone.
  - Each process starts in its own session through a fork-once launcher, so the server keeps no zombies. The `procs` table records pgid, start time, port and log. A row counts as alive only while the pgid exists and its start time still matches, which guards against pid reuse.
  - Backends come up first, so a frontend's `${URL:<repo>}` is set at build time. `${SERVICE:<name>}` gives a service's host and port.
  - Installs and builds take one of the machine's heavy slots (default 2, a `flock` per slot). When all are held, the tool refuses `busy` and names the holders.
  - A side's DB is copied to `<side>_seeded` right after seeding. Scratch DBs are cloned from that copy, because Postgres cannot copy a database while a server is connected to it.
  - `build_move` follows the heads that the last `head_check` recorded. It rebuilds a moved repo on a fresh DB and leaves the other repos running.
  - `health` adds one line per recorded process.
- Verify
  - [x] Unit: a killed server leaves a row that the next `build_up` recognizes as stale and reaps. It restarts without a rebuild. A pid reused by another process is not taken for the recorded one.
  - [x] Live: a real backend PR and its paired frontend PR come up from fresh mirrors on two run ports. Health passes all four lines: DB, read-only role, and both servers. A second `build_up` kept the running backend and rebuilt only the frontend.
    - Two profile facts came out of it. With `fill_empty`, an integration token gets a placeholder value, and a placeholder switches the integration on: the frontend's error-reporting plugin called its API. The profile blanks that token. The frontend's type check also needs a 4 GB Node heap on this machine, so the profile sets `NODE_OPTIONS`. Phase 3 setup should propose both.
  - [ ] Perf: **fails on this 8 GB Mac.** 9.3 GB of swap was in use before the build began. The first attempt ran out of Node heap after swapping out about 1.17 million pages in 232 s. The passing attempt, with a warm `.next` cache, still swapped out 148,000 pages (2.3 GB) in 56 s. The frontend server took 316 MiB once it was up. The run folder holds 3.1 GB before teardown, mostly dependencies and build output in the worktrees. Phase 1 cannot fix the machine's baseline swap. Options for the person: close other apps during a review, give the Docker VM less memory, or have a profile run the frontend dev server instead of a production build.

### P1-6 `http_as`, `run_script`, secrets

- [x] Change: `http_as` with host fencing, `run_script` confined to the proof folder, secrets by path, and a redaction filter on every written file.
  - URLs come only from the run's live process rows at 127.0.0.1, and `run_script` is a fence, not a sandbox. Artifacts, command logs, process logs and log tails all pass `secrets.redact`.
- Verify
  - [x] Unit: a request to any host outside the run's URLs refuses. A body over 4,000 characters is written in full to a file.
    - Tests also cover a login, a new login after a 401, and a check that no cookie or password lands in any run file but the session file.
  - [ ] Live: replay one known security finding of the first workspace as the attacker actor.

### P1-7 ledger, verdict, drafts

- [x] Change: `record_finding` with the §8.2 gate, `ledger_merge` with §8.3 dedupe, `verdict` as a pure function, and `draft_review` with the payload hash. A fix round after review: merge refuses ungraded candidates, candidates and SEC- findings pass the full gate, a root shared across repos counts in each PR, claim and trivial are per PR, and the stored draft is the exact hashed text.
- Verify
  - [x] Unit: one test per row of the §8.2 table. Verdict tests per §8.5 for both severity profiles.
  - [ ] Live: the replayed finding from P1-6 records and gives "Changes needed".

### P1-8 teardown, gc, purity lint

- [x] Change: `run_teardown` (stop processes, drop DBs, remove worktrees, release lock, each step checked), `gc`, and `scripts/purity_lint.py`, which fails when the core names a workspace.
  - Teardown stops processes only by recorded group, and never one that holds the server or an ancestor. It removes the run's containers, which drops its databases, plus its worktrees, dumps and build state. Proofs, logs and the ledger stay. A torn-down run no longer holds the run slot.
  - `gc` reaps dead process rows. It removes containers of ended or unknown runs, prunes mirror worktree records, deletes artifacts older than 14 days, and keeps the newest 10 torn-down run folders. It reports what the cache and run folders weigh.
  - The purity lint takes its terms from the machine's workspace config, or from the `GATEKEEPER_PURITY_TERMS` secret in CI, so the repo never names a workspace.
  - Disk caps are not built. `gc` reports sizes, but nothing refuses a build when the disk is low. Carried to Phase 2 with the doctor (P2-5).
- Verify
  - [x] Unit: teardown run twice converges, and keeps the proofs. Teardown never signals its own ancestors. `gc` removes ended run folders beyond `keep` and spares active runs. The purity lint catches a configured workspace's names and passes once they are gone.
  - [ ] Live: after the exit run, no `gk_<run8>_` DB, no registered process, and the run folder is under 2 GB.

P1-7 depends only on P1-1, so it can run alongside P1-2 to P1-6.

## Phases 2 to 7

All phases land in PR #1, per the owner's call on 9 Dec 2026. Each unit is built on its own branch by an agent, reviewed, merged into `phase-0`, and checked by the full suite before the next merge. Exit checks that need a person or an outside action stay open and name what they wait on.

Two dependencies are looser than the table above says. P3-1 needs only the P1-2 config shapes, and P5-1 needs only the P1-3 adapter interface. Both start alongside Phase 2.

### Phase 2: tools, CI trust, posting, doctor

Exit (design plan §12): tool smoke tests green on Linux x86_64, macOS status known per tool, `post_review` refuses every bad case, one real review lands on a scratch repo.

#### P2-1 triggers, CI trust, tests
- [x] Change: `triggers` (FIRE or skip with a reason per tool, from the diff and config `tools`), `ci_trust` (TRUST or NO-TRUST on the exact head SHA, with what must still run locally), `run_tests` (CI env, junit counts, one ledger row per suite and SHA, refuses a `.env` in the worktree).
  - Built in `triggers.py`, `ci.py`, `workflows.py`, `testruns.py` and `tools_ci.py`. A repo's `triggers` config replaces a tool's built-in rule. `run_tests` takes its suites from the head's GitHub Actions workflows and points CI's Postgres and Redis URLs at the run's own containers.
  - `selection` is appended to the CI test command, so a file selection narrows nothing when that command already names a path. Pass `-k` style arguments then.
- [x] Unit: each trigger rule on fixture diffs; `ci_trust` on fixture check runs, including checks on a different SHA; `run_tests` returns the earlier entry for a repeated suite and SHA.
  - `tests/test_ci.py` covers each rule, trust on green, stale, missing and failing checks, and a real suite run from a local remote's workflow. That run checks the clean env, junit counts, the reuse and rerun rules, the `.env` refusal, and a Postgres URL rewritten to a fresh run DB with its password hidden in the log.

#### P2-2 TLC, Hypothesis, Semgrep, gate check
- [x] Change: `run_tlc` with a disk cap, `run_hypothesis`, `run_semgrep` (generic, adapter and workspace rule layers, delta against base), `gate_check` (routes from the adapter, each gated class replayed as the free actor and the control).
  - Each runner returns candidates that `record_finding` accepts as they are, with full output in files under the run. `gate_check` refuses `gate_off` when the control request does not refuse the free actor, and replays the gate classes named in that actor's `expect`.
- [x] Unit: each runner on a toy input that passes and one that fails; `gate_check` finds the planted ungated paid route in the FastAPI fixture.
  - All four ran against real binaries on this Mac. TLC needed `GATEKEEPER_JAVA` and `GATEKEEPER_TLA2TOOLS`, because the `java` on PATH is the macOS stub.

#### P2-3 Schemathesis, UX grid, Bombadil
- [x] Change: `run_schemathesis`, `ux_grid` (routes from the `nextjs` adapter or a manual routes file, shots per viewport, overflow, console, failed requests, axe), `run_bombadil` (off by default, with the proxy cookie fix).
  - Built in `apifuzz.py`, `uxgrid.py`, `bombadil.py`, `toolbin.py` and `tools_live.py`, with the node script, Schemathesis hooks and Bombadil spec under `server/assets/`. Every outside tool is found through `toolbin.require`, which refuses `tool_missing` with its install command. P2-5's cache replaces that one function.
  - `run_schemathesis` diffs the head and base OpenAPI documents from the adapter's new `openapi` capability (`fastapi`, `openapi_only`) and fuzzes only new and changed operations. Actors' sessions reach the hooks in a mode-600 file deleted after the run. Schemathesis's own crash cache is off, because it stores signed headers.
  - `ux_grid` runs Playwright 1.64.0 and axe-core 4.14.1, pinned in `server/assets/node/package-lock.json` and installed with `npm ci --prefix server/assets/node`. The actor's cookies go to the browser through a file, never argv.
  - `run_bombadil` refuses unless the frontend config switches it on and `backend` is a `scratch:<tag>` server. It starts the head frontend build again, pointed at that backend, behind a cookie-injecting proxy in the server process. Values the build baked in, such as client bundles and build-time rewrites, still name the head backend.
  - No pixel diff between base and head shots yet.
- [x] Unit: each runner on a fixture server; `ux_grid` flags a planted overflow.
  - `tests/test_live.py`. `ux_grid` flags the planted overflow at 320 and not at 1440, plus the planted console error, the 404 image and axe `image-alt`. Real Schemathesis finds the planted 500 and the paid route served to the free actor on new operations only, and no session value lands in its output. A stand-in Bombadil shows the app got the actor's cookie through the proxy while its argv holds none. The real-Bombadil test skips on this Mac, which has no binary.

#### P2-4 `post_review`
- [x] Change: `post_review` with the §9.3 contract: head re-check, payload hash match, approval through elicitation, own-PR rule, posts as the person's `gh` login.
  - The approval form carries the shown payload hash, and the post goes ahead only when the answer names the hash of the draft being posted. Every check runs again after the answer.
  - A PR gets one review. A second call returns the recorded post, or a review on GitHub that carries the draft's marker, and posts nothing. A paired run moves to `posted` once every PR has its review.
  - `event` defaults to the verdict's. COMMENT is the only other choice.
- [x] Unit: refuses every bad case (stale head, hash drift, no approval, declined, wrong state, own PR asked to request changes).
- [ ] Live: one review lands on a scratch repo. Waits on the owner naming or creating a scratch repo.

#### P2-5 doctor and tool cache
- [x] Change: `doctor` (per-tool status on this OS), a tool cache with checksums in `tools.lock.json`, and the read-only part of the drift check.
  - Built in `toolcache.py`, `doctor.py`, `disk.py`, `tools_doctor.py` and `server/tools.lock.json`. `toolcache.require` is now the only lookup. It replaced `binaries.find` and `toolbin.require`, and both are gone.
  - A tool lives in `<home>/tools/<name>/<version>/`, with `<version>.json` beside it. That record holds the lock entry's hash and the sha256 of every file. A download is checked against the lock before it is unpacked. The whole folder is checked before every run, and a changed, missing or added file refuses `checksum_failed`. Only `gatekeeper-tools install [tool]` downloads.
  - The lock pins Temurin JRE 21.0.6+7, tla2tools 1.7.4 and Bombadil 0.8.1 by URL, sha256 and size per OS and arch. Bombadil has builds for macOS arm64 and Linux, so the plan's assumption holds. Semgrep 1.188.0 and Schemathesis 4.35.2 go into their own uv venvs. Playwright and axe-core are installed with `npm ci` from `assets/node`.
  - `GATEKEEPER_<TOOL>` points a tool at a file or folder already on the machine, for example `GATEKEEPER_JAVA` and `GATEKEEPER_TLA2TOOLS`. The cache pins it on first use and checks it the same way after that.
  - `doctor` reports each tool as ok, missing (with its install command), unsupported, checksum_failed or broken. It also reports Docker, the disk against its caps, and drift. Drift is a cached version the lock no longer names, a lock entry changed since the install, or files changed since the install. Drift reads only.
  - Disk caps, carried from P1-8: `build_up` and `build_move` refuse `disk_cap` below `GATEKEEPER_MIN_FREE_GB` (5 GB). The run-folder cap is `GATEKEEPER_RUN_CAP_GB` (2 GB), and teardown and doctor read it.
  - Not checksummed: Node and Playwright's Chromium, which come from the system, and Python bytecode caches. Real downloads were not run here, because the tests use only `file://` fakes.
- [x] Unit: a tampered cached tool fails its checksum; doctor reports each tool's status.
  - `tests/test_toolcache.py` uses fake archives. It covers install, tampering (a changed, added or missing file), a download that does not match the lock, unsupported, override pinning, each doctor status, drift without writes, and the disk refusal. `run_tlc`, `run_semgrep`, `run_schemathesis`, `ux_grid` and `run_bombadil` each refuse `checksum_failed` on a tampered tool.

### Phase 3: `/gatekeeper-setup`

Exit (§12): on the first workspace's repos, scripted setup reproduces the hand-written profile with 0 wrong-but-confident fields and at least 80% match, the smoke run passes, and a planted drift is caught.

#### P3-1 scanners
- [x] Change: scanners for repos and pairing, languages, build commands from CI and scripts, DB and services, auth and login, roles, plan gates, CI checks, and branch rules (rulesets API), plus sensitive tiers, UX tokens and the tool recommender. Each value carries its evidence and a status: found, inferred, or ask.
  - They live in `server/gatekeeper_tools/scan/`. The `setup_scan` tool runs them all and writes the result to a file.
- [x] Unit: scanners on the example and fixture repos give the expected values with evidence.

#### P3-2 propose and interview
- [x] Change: `setup_propose` (one confirm screen per repo, questions in batches of up to 5), the `gatekeeper-setup` skill, resumable state.
  - Built in `propose.py` and `tools_setup.py`. Each call asks one step and saves the answer to `~/.cache/gatekeeper/setup/state-<workspace>-<owner>__<repo>.json` before it returns. A client that cannot elicit gets the screen or questions in the result, and the skill passes the person's reply back.
  - The write checks the draft with `RepoConfig` and `load_repo`. A field they reject becomes a required question again. An existing profile is replaced only after an elicited yes.
  - `config.find_secrets` flagged every `auth.token_from`, so no bearer profile could load. It now accepts `cookie:<name>` and `json:<path>`.
- [x] Unit: a scripted interview resumes after a stop and writes a profile that loads.
  - `tests/test_setup_propose.py` stops at batch 2 and resumes there on both protocols. It also covers the plain-text path, a loader rejection that is asked again, and the overwrite refusals.

#### P3-3 validate
- [x] Change: `setup_validate`, the 11-step smoke run through the Phase 1 tools, seed ladder rungs 3 and 4, and fix-it messages.
  - It lives in `validate.py` and `tools_validate.py`. The steps are config, adapters, run, db, seed, build, health, login, gate, routes, and teardown, which runs even after a failure. The first failing step stops the run and names the profile field to change. The report goes to `<home>/setup/validate-<owner>__<repo>.json`.
  - Without a PR, the run builds the base branch tip as PR number 0. The review path seeds before it builds, so db and seed come before build.
  - Rung 3 is the new `db.seed.signup`: each actor signs up as anon through `http_as`. Rung 4 is `profile/seed/drafted.sql`, applied as the `sql` strategy does. A lower rung that seeds gives a WARN, not a pass, because a review cannot sign up before its servers start, and drafted SQL needs a person's review.
  - The gate step retries on a scratch server with `scratch.env_set` before it reports the gate as off.
  - The design plan's tool smokes (TLA+, Semgrep, Hypothesis, Schemathesis, UX grid) are not in it. A frontend repo whose build needs `${URL:<backend>}` fails, because the run holds only the repo under test.
  - Unit: a good profile passes all 11 steps. A wrong migrate command stops at db, and a wrong login path stops at login, each naming its field, and teardown still runs. The ladder climbs to sign-up, then to drafted SQL, in order. A gate that is off fails with flag candidates.
- [ ] Live: the smoke run passes on the first workspace. Waits on running against the first workspace.

#### P3-4 drift and learning
- [x] Change: `setup_drift`, `--update`, the `setup.lock.json` diff, and learning proposals with suppression expiry. Nothing learned is saved without a person.
  - The lock keeps what the scan saw per field (`seen`). `setup_drift` (`drift.py`, `tools_drift.py`) rescans, diffs field by field, and returns each change with its old and new value, evidence, and a level (block for the app set, adapters, entry or a framework name; info for tools and UX; warn for the rest). It writes nothing.
  - `setup_propose` with `update` asks only about the drifted fields through the same screen and batches, then patches the profile and the lock. With no drift it writes nothing.
  - `setup_learn` (`learn.py`) offers one proposal per call from past run ledgers: a tool and root check dropped in at least 2 PRs becomes a suppression, and a gate class no route carried in 2 PRs' gate checks becomes a removal. Approve (elicitation or relayed reply), reject, or later. An approved suppression goes to `learned/suppressions.yml` with a 90-day expiry. `record_finding` records a finding it matches as dropped, naming it, and never suppresses a hard-block grade.
  - Scan file reads were cached for the life of the server, so a rescan in the same session saw old files. The cache is now per scan.
- [x] Unit: a planted drift is caught. A learned rule needs approval and expires.
  - `tests/test_setup_drift.py`: a changed migrate command and a new CI test job are caught with evidence and nothing is written; a framework swap blocks; `--update` patches only what drifted and keeps earlier answers; a suppression is not applied before approval, applies through its expiry day, and stops the day after.

### Phase 4: skills, agents, first workspace profile, corpus

Exit (§12): the corpus passes, and two people each run a live review and get drafts they would post. The second half waits on people.

#### P4-1 skills
- [x] Change: the master and five area skills plus the tla and g10 briefs, ported from the V2 skills onto the tools, with workspace names replaced by profile placeholders. Master skill near 25 to 35 KB. Done: `skills/gatekeeper/SKILL.md` is 34.5 KB, with `findings.md`, `rereview.md`, `briefing.md` and `sources.md` beside it. `workspace_show` now returns each repo's config and profile folder, and a healthy run moves to helpers on its first finding or merge. `gatekeeper-hello` removed.
- [x] Unit: the purity lint passes on `skills/`. Every tool a skill names exists on the server. Done: `server/tests/test_skill_tools.py` checks skills and agents against the live tool list and the config schema.

#### P4-2 commands, agents, hooks
- [x] Change: `/gatekeeper`, `/gatekeeper-setup`, `/gatekeeper-post` commands for both apps, generated agents, and hooks. Done: in Claude Code each command is the skill of that name (a command file of the same name would collide with it), with an `argument-hint`; `skills/gatekeeper-post` is new and runs the master's step 11. Cursor gets thin `cursor/commands/` files that load the same skills. Every agent may now write: `agents.src.yml` gives each a `writes` scope (`proofs` or `run`), and `hooks/guard.py` enforces it in Claude Code, which names the agent to hooks. The same guard refuses, during a run, GitHub writes outside `post_review`, commits and pushes in run worktrees, env-file reads and env dumps, and `DROP DATABASE` outside the run prefixes, plus curl to other hosts from an agent. Fix after the first live use: these rules applied to every session on the machine while any run stayed unposted, so a drafted run blocked thread replies on unrelated PRs and scratch-database drops in other sessions. They now apply only to a run's own calls: a gatekeeper agent, a command inside a run folder, or a GitHub write whose target repo (from `-R`, a `repos/` path, a URL, GraphQL owner and name, else the folder's remotes) is one a run reviews. Any session is still refused a drop of an active run's database. Second fix: a drafted run left unposted still stopped its owner's own GitHub writes. Now only a gatekeeper agent is blocked; the person's calls go ahead with a warning to them and the model (`systemMessage` plus `additionalContext`, no permission decision). Cursor names no agent, so there every rule warns.
- [x] Unit: both manifests validate, and the generated files are current. Done: `server/tests/test_hooks.py` runs the guard on both apps' events against a real registry; `test_skill_tools.py` checks every command loads a skill that exists.
- [ ] Live: the guard fires in each app. Cursor's hooks do not name the calling agent, so write scopes hold only in Claude Code; Cursor's neutral answer (`continue`) and Claude Code's `agent_type` value for plugin agents are read from the docs, not yet seen live.

#### P4-3 profile and corpus
- [x] Change: the corpus manifest and runner, and a sanitized `examples/` profile shaped like the first workspace.
- [ ] Live: the corpus passes 3 runs. Waits on a corpus repo (open question 9).

#### P4-4 tool gaps from the skill port
- [x] Change: four steps the skills worked around now have tools.
  - A frontend PR alone. A PR app whose config names a backend outside the run through `${URL:...}` gets that backend as a companion, when its repo lists the backend's repo in `pairs_with`. The companion is built at its base branch tip, pinned once per run in `state/companions.json`, on both sides. `build_up` marks it `companion`. Health, `http_as`, `scratch_up`, `db_query` and the UX tools see it, and runners never pick it, because it is not reviewed. An unpaired backend refuses `not_configured`. `setup_validate` now smokes a frontend repo the same way.
  - `run_scratch_test` runs a `.py` test with the app's own pytest, or a JS or TS test with its vitest or jest, from the proofs folder. The test is copied into the head worktree as `gkscratch_<name>`, in the folder it mirrors under `proofs/<area>/scratch/` or the folder named in `place`. It gets the app's env and, when the app has a database, a fresh clone of the seeded one. Afterwards the copy and every other untracked file it added are removed. A per-worktree lock, which `run_tests` also takes, refuses `busy` while the other holds it, and taking it removes a copy a crashed call left. The log goes to `proofs/<area>/out/`, and the result names `proof` and `proven_at` for `record_finding`.
  - `db_query` runs one statement as `gk_<run8>_ro` in a read-only transaction that is rolled back. A write refuses with the new code `read_only` and its SQLSTATE: 25006 inside the transaction, 42501 from the role when a `COMMIT` escapes it. A query is read through a cursor, so at most `max_rows` + 1 rows (cap 5000) leave the server. The statement and the CSV result are saved under `sql/` in the run folder.
  - `amend_finding` changes one finding after `ledger_merge`, such as setting `accepted_ticket`. The finding passes the evidence gate again and the ledger is merged again in one transaction, which also drops the grading. A graded, drafted or approved run goes back to `merged`, a new transition, so `verdict` and `draft_review` must run again. Each change keeps a row in the ledger's `amendments` table with the reason and the finding before and after. It refuses once any review from the run is posted.
  - The master, code, stress and architecture skills and `findings.md` call the new tools instead of the workarounds.
- [x] Unit: one test file per gap, through the real stdio server.
  - `tests/test_companions.py`: a frontend PR alone builds its paired backend at the base tip and passes health; an unpaired backend is refused by name; `setup_validate` passes on the frontend repo.
  - `tests/test_scratch_tests.py`: a scratch test sees the repo's `conftest.py` fixture and the app's env, leaves `git status --ignored` empty, and its failing log records as a `tested` proof. A copy left by a crash is removed, a held worktree refuses `busy`, and a path outside the repo refuses.
  - `tests/test_db_query.py`: rows are capped and saved, the query runs as the helper role, `EXPLAIN` works, a `DELETE` refuses `read_only` with 25006, a `COMMIT` escape refuses with 42501, and the rows are still there.
  - `tests/test_amend.py`: setting `accepted_ticket` on a drafted run's blocker sends it back to `merged`, `draft_review` refuses until `verdict` runs again, the verdict turns ready, and the audit row holds both versions. A refused amendment changes nothing, and a posted run refuses.

#### P4-5 library apps
- [x] Change: a repo with no HTTP app (a package, a CLI, an MCP server over stdio) can be set up and reviewed. Setup on this repo found the gap: no role fit it, `build.processes` needed an entry, and a run could not reach `healthy` without a process that answers.
  - `config.Role` gains `library`, and `Role.serves` is the one rule. A backend or frontend needs `build.processes`. A library may not have `build.processes`, `auth`, `actors` or `gates`, and `${URL:...}` may not name it.
  - `build_up` runs a library's install, prebuild and build steps in a heavy slot, starts nothing, and reports `url: null`. `health` gives it one line, `<short>.<app>.built`, which passes when the build marker holds the run's head SHA. DB lines run as for any app.
  - `build.require_server` refuses the new code `no_server` when a tool that reaches a live server is pointed at a library, or names nothing and no app in the run serves. `http_as`, `run_script`, `scratch_up`, `gate_check` with a target, `run_schemathesis`, `ux_grid` and `run_bombadil` call it. The tests, Semgrep, Hypothesis, TLC and scratch-test runners, `triggers`, `ci_trust` and the ledger flow are unchanged. The Hypothesis and TLA triggers also read a library's files.
  - The repos scanner proposes a library app, inferred, in a repo with no web framework and no OpenAPI file, for each folder whose `pyproject.toml` declares a project or whose `package.json` declares `bin`, `main`, `exports` or `module`. The evidence is the strongest line, such as `[project.scripts]`. A library gets no process, adapter or entry question, and the tool recommender turns gate check, Schemathesis and the UX grid off.
  - `ci.check_names` was found with an empty list when the base branch had no check runs yet. It is now inferred from the workflow jobs, with the empty API answer as evidence.
- [x] Unit: `tests/test_library.py` builds a library from a local git remote through `build_up` (install, prebuild and build ran; no process started), `health` (one `built` line, run `healthy`), and `run_tests` (its CI suite passes). Each of the seven live-server tools refuses `no_server`, and a marker at another SHA fails `health`. `test_config.py` covers the role rules and a `${URL:...}` to a library. `test_scan.py` scans a library fixture whose dev group lists FastAPI, and infers check names when the base branch has no check runs.

### Phase 5: more stacks and public fixtures

#### P5-1 adapters
- [x] Change: `django_drf`, `openapi_only` and `manual` adapters, and `nextjs` route discovery for the UX grid. Each passes the adapter contract on its own fixture app.
- [x] Unit: the contract kit passes for each adapter.

#### P5-2 fixtures, setup tests, generic packs
- [x] Change: fixture apps with planted bugs and clean twins, setup tests on every fixture, generic pitfall lists and Semgrep packs.
  - `tests/fixtures/pairs/<fixture>/` holds one feature PR (scheduled reports) on each P5-1 fixture, written twice: `planted/` and `clean/`, laid over the fixture as head. They differ in one diff hunk per bug. `manifest.yml` names each bug, its tool, and the check and line of its candidate. Planted: an ungated paid route on all five stacks (`gate_check`), a lookup by id with no tenant filter, SQL built from input, and a logged secret on fastapi, django_drf and nextjs, plus a logged secret on manual and a `dangerouslySetInnerHTML` sink on nextjs (Semgrep).
  - New rules: generic Python `sql-built-from-string`, `sql-lookup-by-id-only` and `secret-in-log`; generic JS/TS `js-sql-built-from-string` and `js-secret-in-log`; `django_drf` `orm-lookup-by-id-only`; `nextjs` `react-html-sink` and `prisma-lookup-by-id-only`.
  - `tests/fixtures/golden/<fixture>.yml` holds the true value of every field the setup scan fills, checked by reading each fixture. The scan inferred `/health` for Django's `health/` route, which would 404, so the health path now keeps the trailing slash it was written with.
  - Pitfall lists per stack are in `reference/pitfalls/stacks/`, with IDs like `PF-DJANGO-3` and the tool or rule that checks each item. The purity lint now scans `reference/`.
  - `tests/test_pairs.py`: the real `run_semgrep` and `gate_check`, through the server, flag every planted bug at its manifest line and return no candidate on each clean twin. The setup scan on each fixture and on both pair heads gives 0 wrong-but-confident fields and 0 wrong guesses against the golden. A changed golden value fails as wrong but confident.
- [ ] Live: forks of the public template repos. Waits on open question 7.

### Phase 6: release
- [x] Change: container image with the services container, install and setup docs, adapter authoring guide, licence, versioning policy, and a security note on setup running a repo's build.
  - `Dockerfile` (default target: server and every pinned tool, installed by `gatekeeper-tools install` through the tool cache; `ci` target: plus the Claude Code CLI). Base images pinned by digest, `gh` by sha256. Built once on this Mac (linux/arm64): layers about 2.25 GB, `ci` adds 338 MB; Chromium and its libraries, Semgrep and Java are most of it. `doctor` inside the image: 8 tools ok, 0 drift, and Docker ok through a mounted socket. Nothing was pushed.
  - Services stay per-run sibling containers from the workspace's CI images, started through the host's Docker socket with host networking, so no compose file. `GATEKEEPER_TOOL_CACHE` moves the tool cache apart from home, so the image carries its tools while home is a volume.
  - Docs: `docs/install.md`, `setup.md`, `adapters.md`, `security.md`, `versioning.md`, linked from the README. Licence: Apache-2.0, since the design plan leaves MIT or Apache-2.0 open (question 15). `tests/test_release.py` fails when the five version strings disagree.
- [ ] Live: marketplace listing and a clean-machine install. Waits on the owner, because publishing is outward.

### Phase 7: CI mode (optional)
- [x] Change: a GitHub Action that runs the server in container mode and writes the briefing and drafts as a check summary and artifact. It never posts. `/gatekeeper-post <run>` posts locally after a head re-check and approval.
  - `action/action.yml` (composite) runs the `ci` image with the Docker socket and host network; `action/entrypoint.sh` runs Claude Code headless, then `gatekeeper-tools ci-export`. Example workflow and artifact layout in `docs/ci-mode.md`.
  - `GATEKEEPER_CI=1`: `post_review` refuses `ci_mode` before any other check, and `draft_review` writes the run's artifact (manifest, ledger copy, redacted briefing, readable drafts).
  - `ci_import` registers an artifact as a drafted run, `ci<actions run>-<run>`, that holds no run slot; `post_review` then posts it unchanged. Unit: `tests/test_cimode.py` covers the refusal, the export, an import that posts after approval, a moved head, a disagreeing manifest, and re-import.
  - The P4-2 `/gatekeeper-post` command still has to call `ci_import` when given a folder.
- [ ] Live: two weeks on a real workspace. Waits on the owner.
