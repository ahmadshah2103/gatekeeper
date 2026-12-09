# Set up a workspace

A workspace is the set of repos one review can span, for example an API and the web app that calls it. `/gatekeeper-setup` learns each repo once: how to build, migrate and seed it, who the test users are, which routes are gated, and which checks CI already runs. The core of the plugin knows none of this. It reads it all from the profile setup writes.

Before you start, read [security.md](security.md). Setup's last step builds and starts each repo with its own commands.

## Run it

Open any repo of the workspace in Claude Code or Cursor and run:

```text
/gatekeeper-setup
```

It asks for a workspace name (lowercase letters, digits, `-` or `_`) and, for each repo, its `owner/name` and the path of your local clone. Then, per repo:

1. **Scan.** Scanners read the repo and its GitHub settings: languages and frameworks, build and test commands from CI and package scripts, databases and service images, login and roles, plan gates, the checks CI runs, branch rules, sensitive paths and UX tokens. Each value carries its evidence (a file and line, or an API call) and a status: found, inferred, or ask.
2. **Confirm.** One screen shows every found or inferred value with its evidence. Approve it all at once, or name the fields you want to be asked about instead.
3. **Questions.** What the scan could not answer comes in batches of up to five, each with a default. A skipped question leaves a named gap, and the checks that need it report `not checked`. Setup never asks for a secret, only for the path of the file that holds one.
4. **Write.** The profile is checked with the same loader a review uses. A field it rejects becomes a question again. An existing profile is replaced only after you say yes in the app.
5. **Validate.** The `setup_validate` tool does a smoke run through the same tools a review uses: config, adapters, run, db, seed, build, health, login, gate, routes, teardown. The first failing step stops the run and names the profile field to fix. Teardown runs even after a failure. The setup skill does not start it on its own yet, so ask the app to run `setup_validate` for each repo once the profile is written. This is the step that runs the repo's own build.

The interview is saved after each answer in `~/.cache/gatekeeper/setup/`, so a stopped setup resumes where it stopped.

## What it writes

Setup writes files and leaves them untracked. It never commits. It returns the `git add` command for you to run if you want the profile in the repo.

```text
<repo>/.gatekeeper/
├── config.yml          apps, build, db, services, auth, actors, gates, tools, CI checks
├── setup.lock.json     what the scan saw per field, for drift checks
├── profile/            facts too long for config.yml: seed scripts, probes, Semgrep rules, UX rules
└── learned/            suppressions you approved, each with an expiry
~/.config/gatekeeper/workspaces/<workspace>.yml   your machine file, never committed
```

The machine file holds only local paths:

```yaml
repos:
  acme/api: /Users/you/code/api
  acme/web: /Users/you/code/web
env_files:
  acme/api: /Users/you/.secrets/acme-api.env   # mode 600, read into the child process only
dev_password_file: /Users/you/.secrets/acme-dev-password
postgres: services-container
external_profiles: false
```

With `external_profiles: true`, each repo's profile lives under `~/.config/gatekeeper/workspaces/<workspace>/<owner>__<repo>/` instead of in the repo. Use that when the team has not agreed to commit a profile.

Two complete examples are in the repo. `examples/acme/` is a Django backend with a React frontend, profiled in the repos. `examples/kestrel/` is a FastAPI backend with a Next.js frontend, profiled outside them.

## Review, then post

```text
/gatekeeper acme/api#142
/gatekeeper-post <run>
```

`/gatekeeper` builds the PR, runs the reviewers and tools, grades what they prove, and drafts one GitHub review per PR. `/gatekeeper-post` posts a draft only after it re-checks that the PR head has not moved and you approve the exact text in the app. See [security.md](security.md#the-approval-gate).

## When the repo changes

A profile goes stale when the repo changes how it builds or logs in.

- `/gatekeeper-setup --check` rescans and diffs the result against `setup.lock.json`. It shows each changed field with its old and new value, its evidence, and a level: block for a changed framework, app set, adapter or entry, warn for most fields, info for tools and UX. It writes nothing. A block means reviews of that repo may be wrong until you update.
- `/gatekeeper-setup --update` asks only about what drifted and patches the profile. With no drift it writes nothing.
- `/gatekeeper-setup --learn` offers what past reviews taught, one item at a time: a check you dropped as noise in two or more PRs becomes a suppression, or a gate class no route carried becomes a removal. Nothing is saved unless you approve it. Suppressions expire after 90 days and never hide a finding graded to block a merge.

## When a step fails

| Step | Usual cause | Fix |
|---|---|---|
| db | The migrate command needs env the profile does not give | Add the key to the repo's committed example env file, or the path of your env file to the machine file |
| seed | No seed command, or it needs a running server | Setup offers sign-up through the API, then a drafted SQL seed for you to review |
| build | Not enough memory or disk | `GATEKEEPER_HEAVY_SLOTS=1`; free 5 GB; for Next.js, raise the Node heap in `build.env` |
| login | Wrong login path, body type or token field | Fix `auth.login` in `config.yml` |
| gate | The control request does not refuse the free actor | Check `gates.control` and the free actor's plan in the seed |

The `doctor` tool reports every review tool, Docker, free disk, and drift in the tool cache.
