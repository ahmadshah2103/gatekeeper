# Example workspace: kestrel

A full two-repo profile in the shape `/gatekeeper-setup` writes: a FastAPI backend with Postgres and Redis (`kestrel-labs/kestrel-api`) paired with a Next.js frontend (`kestrel-labs/kestrel-web`). Every name, domain and path here is made up.

This folder is a whole config folder, laid out like `~/.config/gatekeeper/`:

```text
workspaces/
├── kestrel.yml                              # the machine file: clone paths, Postgres mode, external profiles
└── kestrel/
    ├── kestrel-labs__kestrel-api/
    │   ├── config.yml                       # apps, build, db, services, auth, actors, gates, scratch, CI
    │   └── profile/
    │       ├── migrate.sh                   # PLACEHOLDER migrate step
    │       └── seed/seed.py                 # PLACEHOLDER seed: prints the actor contract only
    └── kestrel-labs__kestrel-web/
        └── config.yml                       # Next.js app in apps/web, UX settings
```

`external_profiles: true` keeps each repo's profile here instead of in the repo's own `.gatekeeper/`. The server tests load it with `GATEKEEPER_CONFIG` pointed at this folder, so it always parses:

```sh
GATEKEEPER_CONFIG=examples/kestrel uv run --project server python -c \
  'from gatekeeper_tools.config import load_workspace; print(load_workspace("kestrel").name)'
```

What each part shows:

- **Pairing.** Each repo names the other in `pairs_with`, and each frontend or backend URL reaches the other through `${URL:api}` and `${URL:web}`.
- **Actors.** Three tenants: a paid one with every role, `other-owner` for cross-tenant checks, and a free tenant whose actors must get 402 on the control request.
- **Gates.** Dependency names and globs per gate class, and the control request that proves the plan gate is on.
- **Scratch.** Flags the run turns on, and vendor keys it blanks so a review never calls a paid API.
- **CI.** The checks the review trusts, and the ones it ignores.

The seed and migrate scripts are placeholders. Replace them with your own before a real build.
