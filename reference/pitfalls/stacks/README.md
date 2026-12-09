# Stack pitfall lists

One list per built-in adapter: [fastapi](fastapi.md), [django_drf](django_drf.md), [nextjs](nextjs.md) and [openapi_only](openapi_only.md). Each item is a mistake that stack makes easy, with what to look for in a diff.

A finding cites an item by its ID in `check`, for example `check: ["PF-DJANGO-3"]`, and names the diff line that shows the mistake. A pitfall cited without a diff line stays a checklist note.

The **Checked by** column says what can flag the item without a reader:

- `gate_check` compares a new route's gates with its siblings'.
- `SG-RULE-<id>` is a Semgrep rule in `server/gatekeeper_tools/data/semgrep/`. The generic pack runs on every app, and an adapter's pack runs on apps with that adapter.
- `run_schemathesis`, `run_hypothesis` and `ux_grid` are the live runners.
- **read** means only a reader catches it.

A workspace adds its own items in `<repo>/.gatekeeper/profile/pitfalls/`. These lists stay generic: no workspace, repo or table names.

The fixtures in `server/tests/fixtures/pairs/` plant one bug for each row that a tool checks, and `tests/test_pairs.py` proves the tool flags it on the planted PR and stays quiet on the clean twin.
