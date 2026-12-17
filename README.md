# gatekeeper

gatekeeper is a pull-request reviewer for Claude Code and Cursor that proves its findings on a real build. It checks out the PR, builds it, migrates and seeds a scratch database, starts the app, and sends reviewers for code, UX, architecture, security and stress testing against what is actually running. A finding needs proof (a failing test, a replayed request, a screenshot, a model-checker trace) before it gets a severity. The plugin then drafts a GitHub review and posts it only after you approve its exact text.

## Quick start

1. Install it (requirements in [docs/install.md](docs/install.md)):

   ```text
   /plugin marketplace add ahmadshah2103/gatekeeper
   /plugin install gatekeeper@gatekeeper
   ```

   In Cursor, clone the repo into `~/.cursor/plugins/local/gatekeeper`.

2. Install the pinned review tools once, from the plugin's `server/` folder:

   ```sh
   uv run --frozen gatekeeper-tools install
   ```

3. Open one of your repos and set up the workspace. Setup scans each repo, shows what it found with evidence, and asks only what it could not tell:

   ```text
   /gatekeeper:gatekeeper-setup
   ```

4. Review a PR, or a backend PR and its frontend PR together:

   ```text
   /gatekeeper:gatekeeper acme/api#142
   /gatekeeper:gatekeeper acme/api#142 acme/web#88
   ```

5. Post the drafted review once you have read it:

   ```text
   /gatekeeper:gatekeeper-post <run>
   ```

In Cursor the commands are `/gatekeeper-setup`, `/gatekeeper` and `/gatekeeper-post`.

## What a review does

- **Builds the PR for real.** It uses git worktrees for the head and base, and Postgres and Redis from the same images your CI uses. It runs the repo's own migrations and seed, and logs in as your test users.
- **Runs area reviewers in parallel.** It reviews code, UX, architecture and security, and runs stress tests. Diffs that touch state machines, numbers or high-risk paths also get a TLA+ model check, a "how could this number lie" checker and an independent replay of each P0 or P1 candidate.
- **Grades every finding through an evidence gate.** Findings get a P0 to P3 or U1 to U3 severity only with proof from the PR's head commit. Unproven claims stay out of the review.
- **Computes the verdict:** "Ready to merge" or "Changes needed (do not merge)", with the reasons.
- **Drafts one GitHub review** with inline comments. `post_review` refuses unless you approve the draft's exact hash in the app, and re-checks that the PR head has not moved.
- **Tears everything down** when the run ends: processes, containers, databases and worktrees. Proofs, logs and the findings ledger stay in the run folder.

Hooks back this up. While a run is open, its agents cannot commit, push, post to GitHub outside `post_review`, read env files, or drop databases outside the run's own prefix. Your own commands are never blocked: the hook only warns you. See [docs/security.md](docs/security.md#the-hooks).

## What it supports

| Area | Today |
|---|---|
| Backends | FastAPI, Django REST Framework, any app with an OpenAPI spec, or a hand-written route list |
| Frontends | Next.js |
| Other repos | Libraries, CLIs and packages, reviewed without a running server |
| Data | Postgres (including PostGIS) and Redis |
| Auth | Session cookies and bearer tokens |
| Security rules | Semgrep packs for Python and JavaScript/TypeScript |
| Platforms | macOS and Linux. Windows is not supported |
| CI | A GitHub Action drafts reviews in CI, and you post them from your machine ([docs/ci-mode.md](docs/ci-mode.md)) |

To support another framework, see [docs/adapters.md](docs/adapters.md).

## Docs

- [Install](docs/install.md): requirements, both apps, the pinned tools, and container mode.
- [Set up a workspace](docs/setup.md): what setup scans, asks and writes.
- [Security](docs/security.md): what a review runs and can touch, secrets, and the approval gate. Read this before your first review: a review runs the PR's own build commands on your machine.
- [CI mode](docs/ci-mode.md): drafts on GitHub Actions, posted later from your machine.
- [Writing an adapter](docs/adapters.md): support another framework.
- [Versioning](docs/versioning.md): what a version number promises.
- [Plan](docs/plan.md): every unit of work, how it was verified, and what is still open.

## Contributing

Branch from `development` and open a pull request. `main`, `staging` and `development` take changes only through PRs, and CI's `check` job must pass before a merge. Merged branches are deleted automatically.

Run the same checks as CI before you push:

```sh
cd server
uv run --frozen ruff check . ../scripts ../hooks
uv run --frozen pytest -q
uv run --frozen python ../scripts/gen_agents.py --check
uv run --frozen python ../scripts/purity_lint.py
uv run --frozen python ../scripts/validate_cursor.py
cd .. && npx -y @anthropic-ai/claude-code plugin validate --strict .
```

The full test suite takes about ten minutes. Tests that need Docker or a pinned tool (Java and TLA+, Semgrep, the browser assets) skip themselves when it is missing. Agent files under `agents/` and `cursor/agents/` are generated from `agents.src.yml`, so edit the source and run `scripts/gen_agents.py`.

Two rules hold for every change:

- **The core never names a company, repo, table or route.** Workspace facts belong in a workspace profile. `scripts/purity_lint.py` fails CI on any tracked file that names one.
- **The plugin is read-only toward the repos it reviews.** It never commits, pushes or posts without your approval.

## Licence

Apache-2.0. See [LICENSE](LICENSE).
