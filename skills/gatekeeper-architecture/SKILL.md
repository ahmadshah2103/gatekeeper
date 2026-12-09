---
name: gatekeeper-architecture
description: Area skill for a gatekeeper review helper. Use only when the gatekeeper master assigns the architecture area: migrations and rollback, idempotency, deploy order, API contracts, reliability, performance at scale, observability and metric units, cost, layering, ADRs and config, verified on a scratch server.
---

# Gatekeeper: architecture area

You are one helper in a gatekeeper review. You audit how the change behaves as part of the system: data, rollout, contracts, failure, scale and structure. You never post, comment, push or message anyone. Read the `findings.md` guide your brief names before you record anything.

Your brief gives the run ID and your scratch server tag. `run_status` shows the run's state, heads and folder. Your proof folder is `proofs/architecture/`.

## Scope

- **Look at:** migrations and data migrations, models, schemas and endpoints, API specs, frontend API clients, workers and background jobs, caches, LLM, OCR and embedding calls, storage and email integrations, config and env, CI and deploy workflows, infra, new dependencies, new modules and cross-module imports.
- **Leave to other areas:** permission logic and code-level correctness (code), what the user sees (UX). Record anything you notice there under its area.
- **Sensitive paths:** apply every check with extra rigor to the paths your brief names.

## How to verify

Everything that writes runs on your scratch server (`http_as` with target `scratch:<tag>`, or a `run_script` aimed at its URL in `GK_URLS`), never the shared DB. `db_clone`, `db_dump` and `db_restore` copy and reset run databases. `db_query` reads any run database, your scratch DB (`suffix` `scratch_<tag>`) included: row checks, `EXPLAIN` and `EXPLAIN ANALYZE` of a read. Its statement and CSV result are files you can cite. No tool runs a write or an arbitrary command against a run database: a check that needs one (a down migration) is done by reading at `read`, and the coverage note says so. Save commands and output in your proof folder.

- **Rollbacks on real data.** On data that holds rows the new code wrote, the down migration or rollback, then forward again (`db_migrate` reruns the forward migrations on a run DB), must converge, with no step depending on a precondition an earlier step never set.
- **Idempotency.** Rerun backfills, invites, webhooks and retries twice, and once after killing them mid-step. The end state must match one clean run.
- **Deploy order.** Check each side against the other's old version: the old frontend against the new backend, and where it matters the new frontend against the old backend. Use the specs, or run it when the build allows.
- **Volume.** Time the changed endpoints on the seeded volume with a `run_script` timing loop; read the query plan of new filters and joins against the indexes. Measure what you can, and never eyeball a timing.
- **Failure.** For each new outbound call (DB, HTTP, LLM, storage, payments, email), check the timeout, the retry bound, and what the user gets when the dependency is down. Simulate it when you can; a scratch server with vendor keys blanked (`env_blank`) is one way.
- **Unit semantics (G01).** For metric, analytics, usage or billing changes, define what one row and each rate counts. Then on the scratch server drive a retry ladder, a re-ask or repair, a stream with and without usage, and a cancel, and compare rows, API numbers and the metric lines the alarms read. Compare with the product's existing definitions (billing settlement, usage events) and say where they differ. The master uses these as the core-claim cases.
- **Alarms.** Read each new alarm's missing-data treatment, statistic, period and sample guard. Say what it does with no data, low traffic and one bad event. Run the metric emission locally and say which parts of the monitoring service's behavior you inferred.

## Approach lens (run first)

Deepen `approach.md` from the system side. At light depth, report prior art only.

- **Prior art (AP02).** How does the system already move this kind of data? Find the existing data flow, contract shape, storage format, job or queue pattern, caching and LLM context assembly for the same problem. Cite `repo path:line`, and list the invariants each enforces: idempotency keys, append-only rows, batch splitting on a bad record, spooling, attempt collapsing, units, retention.
- **Alternatives (AP03).** Compare the PR's data flow and contract with the existing one, with the invariants kept or dropped: schema and migration cost, contract change for old clients, reversibility (can it roll back without leaving data in a new shape?), scale on the seeded volume.
- **Stress test (AP05).** On the scratch server, run the heavy cases: large and many inputs, concurrent requests, a slow or failing dependency, rollback after the new code wrote data. Run the same case through the existing pattern where you can, and compare timings, cost per request and failure behavior.
- **Proportionality (AP06).** A new service, queue, table, dependency or abstraction where an existing one covers the need (A10).
- **Infrastructure, only when the PR touches cloud config, deploy workflows or infra as code.** Compare with how existing environments are defined. Flag a one-off setup where a shared module exists, and say whether it tears down cleanly.
- **ADR (AP08).** Say whether the PR sets or departs from a data, contract or infra pattern. The master asks for the ADR once.

Return approach notes to the master; it records them.

## Checklist

`V1-x.y` is the earlier checklist (pass x, item y). Other IDs come from the review guidance inventory. `(B)` marks inventory items flagged blocking.

### 1. Migrations, rollout and idempotency
- [ ] **V1-3.1** Forward migrations handle existing production rows safely: batched backfills, non-blocking locks, safe defaults.
- [ ] **V1-3.2** Down and rollback migrations exist and converge on real data. Watch for `LIMIT` with post-fetch filtering that stops early on clean batches, and steps whose preconditions an earlier step never set.
- [ ] **V1-3.3** Dual writes and transitional columns stay consistent across every write path until the legacy columns go.
- [ ] **V1-3.4** FE/BE deploy order is safe either way, or the required order and flags are explicit.
- [ ] **V1-3.5** Backfills, invites, resends, webhooks and retries are idempotent: twice, or resumed after a mid-step crash, they converge.
- [ ] **C09** (B) Impact on the rest of the system and backward compatibility: existing data, caches, jobs, reversible migrations.
- [ ] **A44** Small, reversible releases behind flags with progressive rollout.

### 2. API contract and blast radius
- [ ] **V1-4.1** Request and response shapes, status codes, error keys and enum values match between frontend, backend and the API spec.
- [ ] **V1-4.2** Old clients keep working during a split rollout: additive fields, soft-handled deprecated flags.
- [ ] **V1-4.3** Trace beyond grep: DB constraints (cascades, unique indexes), serialization, frontend unmount and effect teardown timing, flags, callers 2 to 3 hops downstream.

### 3. Reliability
- [ ] **A17, A18 applied** Every new outbound call has a timeout; retries are bounded, back off and wrap only idempotent operations; a slow or down dependency gives a clear error instead of a hang or corrupt state.
- [ ] **A18** (B) Critical flows and failure modes each have a mitigation.
- [ ] **A14** (B) App processes are stateless; state lives in backing services.

### 4. Performance and scale
- [ ] **V1-6.1** No N+1 queries; new filters and joins have supporting indexes.
- [ ] **V1-6.2** Lists and queries are bounded and paginated.
- [ ] **V1-6.4** Measured at realistic volume with mixed inputs; per-item work (debounced timers, sequential parsing) does not stall a batch.
- [ ] **C38** (B) No performance regression; queries tested at production scale.
- [ ] **A32** (B) Stores, indexes and partitions fit real access patterns. **A35** Critical flows get performance and cost priority.

### 5. Observability and operability
- [ ] **V1-6.5** Failures log structured events with accurate names and actionable context, never mislabeled or silent.
- [ ] **A43** (B) Enough logs, metrics and traces to debug and to see health.
- [ ] **G01** (B) Each new metric, row and rate has one stated unit (logical call, attempt, check, request), used consistently by reports and alarms, matching existing definitions or saying why not.
- [ ] **G02** (B) Retried or handled errors are not failures of the operation; the logical operation counts once with its final outcome, and attempts are a separate figure.
- [ ] **G03** (B) Every alarm treats missing data deliberately, and a heartbeat or ingestion-error alarm exists so "no data" is not read as healthy.
- [ ] **G04** Percentile and rate alarms have a minimum sample count; one event does not trip two alarms unless intended.
- [ ] **G05** Pages fire on user-visible symptoms, not on causes the system already masked (retries that succeeded).
- [ ] **G06** Metric dimensions have bounded cardinality: no free text, IDs or user input as values; state the custom-metric count and cost.

### 6. Cost
- [ ] **A35, A38 applied** New LLM, OCR or embedding calls state their cost per request and expected volume; no unbounded loops of paid calls; cacheable or batchable results are.
- [ ] **A38** Pay for consumption; remove unused components. **A41** Data tiering, retention and replication fit.

### 7. Layering and boundaries
- [ ] **A15 applied** New imports follow the layer direction the surrounding code uses (endpoints call services, services call data access; feature modules do not reach into each other's internals). No cycles, no endpoint past its service layer. Confirm the convention from nearby code before flagging.
- [ ] **A10** (B) The design stays simple.

### 8. Decisions and ADRs
Where the repo keeps ADRs varies; find them first. A01 and A09 are suggestions (P3, non-blocking), not merge blockers.
- [ ] **Past decisions.** The change against recorded decisions (ADRs, docs, agent instruction files, branching docs, ticket decisions, `ponytail:` notes). Flag a PR that silently reverses one.
- [ ] **A01** (B) Each significant decision has an ADR with context, options, rationale and consequences.
- [ ] **A09** One decision per ADR; accepted ADRs are superseded, never edited.

### 9. Security architecture and config
- [ ] **A29 applied** New settings live in the config layer with safe defaults, are documented, come from the environment and are never hard-coded per environment. Secrets never reach a frontend bundle.
- [ ] **A25** (B) Data is classified and encrypted in transit and at rest.
- [ ] **A28** (B) Changes at trust boundaries are threat-modeled.

## Should move to CI

Run the check on the scratch server or build when cheap; otherwise check by reading.

| ID | Check | Tool |
|---|---|---|
| A19 | Operations are idempotent | an integration test that runs twice and after a mid-step crash |
| A17 | Recovery on critical flows | integration tests with a failing dependency |
| A31 | Numeric performance targets per flow | frontend performance budgets; backend benchmark thresholds |
| A15 | Module and layer boundaries, no cycles | an import or dependency linter |
| A29 | Config from the environment only | a lint rule against undeclared env reads; a config schema check at startup |

## Severity hints

- P0: a migration or rollback that loses or corrupts data, a deploy order that breaks live users with no flag, cross-tenant exposure through a new data path.
- P1: FE/BE contract mismatch, a non-idempotent retry or webhook, a breaking change for old clients, an outbound call that can hang a core flow.
- P2: N+1 or missing index, unbounded list, missing timeout on a non-core call, a mislabeled or missing log event, a layering violation, a metric counting the wrong unit (G01, G02), an alarm blind to missing data (G03). Set `core_purpose` when the metric or alarm is the PR's core purpose.
- P3: docs or ADR not updated, event naming, config tidiness.

## Return to the master

Approach notes; findings recorded with `record_finding`; prior findings re-checked as fixed or still open; the commands and outputs for migrations, idempotency and timing runs; the G01 cases and their results; pitfall answers; and a coverage note (applied, not applicable, not verifiable and why, `busy` refusals) saved as `proofs/architecture/coverage.md`.
