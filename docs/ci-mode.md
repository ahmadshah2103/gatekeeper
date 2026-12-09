# CI mode

CI mode runs a review on GitHub Actions and leaves the drafts for a person. It never posts. The briefing and draft reviews go to the job summary and to an artifact. A person downloads the artifact and posts from their own machine with `/gatekeeper-post`, which re-checks the PR head and asks them to approve the exact text. So every review still goes out under the login of the person who approved it.

## How it works

The action in `action/` builds the `ci` target of the repo's `Dockerfile` (or uses an image you name), then runs it on the runner with the Docker socket and the host network. Inside the container:

1. It writes a machine file that maps the repo to the checkout, mounted at `/work`.
2. It runs Claude Code headless with the plugin: review this PR, draft, write the briefing, tear down.
3. The tool server runs with `GATEKEEPER_CI=1`. `post_review` refuses with `ci_mode` before any other check, and each `draft_review` writes the run's artifact folder.
4. When the agent stops, `gatekeeper-tools ci-export` writes every run's folder once more, now with the briefing.

The action then appends each briefing and draft to the job summary, uploads the folder as an artifact, and fails the job if the review failed.

## Example workflow

```yaml
name: gatekeeper

on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review]

# Read-only. With no write permission, nothing in the job can post a review, whatever the model is told.
permissions:
  contents: read
  pull-requests: read
  checks: read
  actions: read

jobs:
  review:
    # Secrets are not given to PRs from forks. Never switch to pull_request_target for this.
    if: github.event.pull_request.head.repo.full_name == github.repository && !github.event.pull_request.draft
    runs-on: ubuntu-latest
    timeout-minutes: 90
    steps:
      # Check out the base, so the profile the review reads is the one already merged, not the PR's.
      - uses: actions/checkout@v4
        with:
          ref: ${{ github.event.pull_request.base.sha }}
      - uses: ahmadshah2103/gatekeeper/action@<commit sha>
        with:
          workspace: acme
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
```

Pin the action to a full commit SHA. No version of it is released yet.

## Inputs and outputs

| Input | Default | What |
|---|---|---|
| `workspace` | required | The workspace name in the repo's `.gatekeeper/config.yml` |
| `anthropic-api-key` | required | The key Claude Code reviews with |
| `github-token` | `github.token` | Read-only token for PR, check and clone reads |
| `repo` | `github.repository` | `owner/name` of the PR's repo |
| `pr` | the event's PR number | The PR to review |
| `checkout` | `github.workspace` | The checkout to mount at `/work` |
| `machine-file` | empty | A machine file inside the checkout, for paired repos or env files. Its paths are container paths |
| `image` | empty | A `gatekeeper:ci` image you built and host. Empty builds it on the runner, which takes several minutes |
| `claude-args` | empty | Flags for `claude -p`. Empty means `--permission-mode bypassPermissions` |
| `prompt` | empty | Text added to the review prompt |
| `artifact-name` | `gatekeeper-pr-<number>` | The artifact's name |

| Output | What |
|---|---|
| `artifact-name` | The artifact's name |
| `artifact-id` | The artifact's ID |
| `out-dir` | The folder on the runner with one subfolder per run |
| `runs` | Space-separated run IDs |

## The artifact

```text
gatekeeper-pr-142/
├── agent.log                       Claude Code's output
└── acme-api142-r1/                 one folder per run
    ├── manifest.json               run, workspace, PR heads, and each PR's draft ID, sha256 and suggested event
    ├── ledger.sqlite               the run's ledger, holding the exact text each sha256 is taken of
    ├── briefing.md                 the briefing, with secret-shaped strings hidden
    └── drafts/acme__api-142.md     each draft as it would post
```

`manifest.json` has `"format": 1`. A change to this layout is a versioned change, per [versioning.md](versioning.md).

## Posting from your machine

Download the artifact, then run `/gatekeeper-post` on its folder in Claude Code or Cursor:

```sh
gh run download <actions run id> --repo acme/api --name gatekeeper-pr-142 --dir ~/gatekeeper-ci/142
```

```text
/gatekeeper-post ~/gatekeeper-ci/142
```

The command calls two tools:

1. `ci_import` with the folder. It checks that each draft the manifest names is the latest in the ledger and still matches its sha256, then registers the run on this machine as `ci<actions run id>-<run>`, in state `drafted`. The imported run holds no ports, processes or containers, so it does not block a local review. Importing the same artifact again returns the same run, posted or not. A different artifact under the same ID is refused.
2. `post_review` with that run, once per PR. This is the same tool a local review posts with, with every check: the head must still be the drafted commit, the event must be the verdict's or COMMENT, and you approve the payload's sha256 in the app. If the head moved, run `/gatekeeper` locally for a fresh review.

When you are done, `run_teardown` on the imported run marks it torn down. Its folder stays, like any run's proofs, until `gc` prunes it.

## Limits

- The runner needs Docker and the host network, so use a Linux runner. Give it enough memory for the repo's own build plus Postgres; a frontend production build alone can take several GB.
- The agent runs with permission prompts off inside a throwaway container. It can run shell commands and reach the network. The read-only token, the server's `ci_mode` refusal and the job's lack of write permissions are what keep it from posting.
- Paired repos need a second checkout and a `machine-file` that maps both. The action mounts only one checkout, at `/work`; mount the second inside it, for example with `actions/checkout`'s `path:`.
- Secrets the build needs (env files) must be written to files by an earlier step and named in the `machine-file`.
- CI mode has not run on a real workspace yet. That check waits on the owner.
