# gatekeeper

`gatekeeper` is a PR-review plugin for Claude Code and Cursor. It is not built yet.

You run `/gatekeeper-setup` once per workspace, then `/gatekeeper <PR>` for each review. A review builds the PR, runs area reviewers for code, UX, architecture, security, and stress, and runs the formal tools that the diff triggers. Every finding needs proof before it gets a severity. The plugin then drafts a GitHub review. Nothing is posted until you approve the exact text.

## Status

The repo is at phase 0, the spike. The plan lives outside the repo in `gatekeeper-handoff/plan/gatekeeper-plugin-plan.md`, because it names a private workspace.

Phase 0 checks these assumptions before any core code is written:

1. One plugin with both manifests loads in Claude Code and Cursor and passes each app's validator.
2. A tool can refuse to post until the person approves through an MCP elicitation, in both apps.
3. Postgres with PostGIS and pgvector is reachable on a local server or in a container.
4. Agent files for both apps can be generated from one source.

## Docs

- [Install](docs/install.md): requirements, both apps, the pinned tools, and container mode.
- [Set up a workspace](docs/setup.md): what `/gatekeeper-setup` scans, asks and writes.
- [Security](docs/security.md): what a review runs and can touch, secrets, and the approval gate.
- [CI mode](docs/ci-mode.md): drafts on GitHub Actions, posted later from your machine with `/gatekeeper-post`.
- [Writing an adapter](docs/adapters.md): support another framework.
- [Versioning](docs/versioning.md): what a version number promises.

## Licence

Apache-2.0. See [LICENSE](LICENSE).

## Rules for this repo

- The core never names a company, repo, table, or route. Workspace facts belong in a workspace profile.
- The plugin is read-only toward reviewed repos. It never commits, pushes, or posts without approval.
