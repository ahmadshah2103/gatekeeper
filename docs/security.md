# Security

gatekeeper reviews a PR by building and running it. That is what makes its findings proofs instead of guesses, and it is also the main risk. This page says what the plugin runs, what it can touch, and what stops it from posting without you.

## Setup and review run the repo's own code

`/gatekeeper-setup` and `/gatekeeper` run commands that come from the repo, not from the plugin:

- the install, prebuild, build, migrate, seed and start commands in the profile's `config.yml`, which setup proposes from the repo's CI files and package scripts;
- the test commands from the head's GitHub Actions workflows, when a review runs `run_tests`;
- whatever those commands pull in: package install scripts, build plugins, migrations, seed scripts.

A review builds the PR's **head**. Anyone who can open a PR against the repo can change those scripts, so a review runs the PR author's code on your machine, as your user, with your network and access to your home folder. Setup's smoke run, `setup_validate`, runs the base branch's commands in the same way.

What limits a command:

- **Environment.** A command gets only `PATH`, `HOME`, `USER`, the shell, locale, temp and cache variables, the repo's committed example env files, the env files your machine file names, and the profile's `build.env`. The server's own environment, your shell's tokens and your `gh` credentials are not passed.
- **Paths.** Builds run in worktrees under the run folder, from plugin-owned git mirrors. Your own clone is only read, as an object source for the first mirror.
- **Processes.** Each server starts in its own process group, recorded with its start time. Teardown stops only recorded groups, never one that holds the tool server or its parents.
- **Databases.** Every database name is built from the run's prefix, so a tool cannot drop or restore one outside the run. Reviewers read through a role that health proves cannot write.

None of that is a sandbox. A build script can read any file your user can read. Review only PRs from people you would let run code on your machine. For anything else, run in [container mode](install.md#container-mode) on a machine you can throw away, or in [CI mode](ci-mode.md) on a fresh runner.

### Container mode does not contain Docker

Container mode keeps your home folder and secrets out of reach, because only what you mount is inside. It needs the host's Docker socket to start each run's Postgres and Redis, and that socket controls the host's Docker. Code that runs in the container can use it to start a container that mounts the host's disk. Treat container mode as protection for your files on a disposable host, not as isolation from a hostile PR. The plan's "no network after install" mode is not built.

## What the plugin can touch

| What | Reads | Writes |
|---|---|---|
| Your clones | Objects for the first mirror clone; `.gatekeeper/` | Only `.gatekeeper/` during setup, after your yes, left untracked. Never a commit |
| `~/.cache/gatekeeper/` | | Run registry, mirrors, locks, setup state, the tool cache |
| `~/gatekeeper-runs/<run>/` | | Worktrees, logs, proofs, the ledger, the briefing |
| `~/.config/gatekeeper/` | Machine files, external profiles | Only through setup, after your yes |
| Env and password files you name | Into the child process only, never onto a command line | Never |
| Docker | Containers labelled with this gatekeeper home | Starts and removes only those, named `gk-<run>-...` |
| GitHub | PRs, diffs, checks, workflow logs, branch rules, reviews, through your `gh` login | One review per PR, through `post_review`, after your approval |
| Network | GitHub; tool downloads during `gatekeeper-tools install` only, from the URLs pinned in `tools.lock.json` | The repo's own commands reach whatever they reach. `http_as` and `run_script` refuse any host but the run's own `127.0.0.1` servers |

## Secrets

- Config holds paths, never values. The config loader refuses a value that looks like a secret and names the key.
- Env files load into the child process only. Keep them mode 600; the plugin does not check this for files it did not write.
- Passwords and session cookies go to tools through files with mode 600 or through stdin, never through argv. Bombadil, which only takes a cookie on its command line, runs behind a local proxy that adds the cookie instead.
- Every log, proof and artifact the server writes passes a redaction filter for known values, auth headers, bearer tokens and JWTs. So does a CI run's briefing before it goes into the artifact.
- The server calls `gh` and never reads its token. `doctor` reports only whether you are logged in.

## The approval gate

`post_review` is the only tool that writes to GitHub. It posts only when all of these hold, and checks them again after you answer:

1. The run is drafted, and the stored draft still matches the sha256 it was drafted with.
2. The PR's head is the commit the draft was written on. A moved head refuses with `head_moved` before you are asked.
3. The event is the verdict's, or COMMENT. GitHub refuses REQUEST_CHANGES on your own PR, so the tool offers COMMENT.
4. You approved in the app. The server asks through an MCP elicitation that shows the PR, head, event, comment count, the start of the text, and the payload's sha256. The model cannot answer that form, and the answer must name the hash of the draft being posted. In Claude Code the tool also carries `anthropic/requiresUserInteraction`, so it always prompts.

An app that cannot show the form (a headless run, `claude -p`) gets a refusal, never a post. A review that already landed is found by the marker in its body and returned instead of posted again. Posts go out as your own `gh` login; there is no bot identity.

In CI mode, `post_review` refuses with `ci_mode` before any of these checks. See [ci-mode.md](ci-mode.md).

## The hooks

A hook (`hooks/guard.py`) watches shell, file-write and GitHub MCP calls that belong to an open run. Those are a gatekeeper agent's calls, commands inside a run folder, and GitHub writes to a repo the run reviews. It catches GitHub reviews, comments and merges outside `post_review`, commits and pushes in run worktrees, reads of env and key files, environment dumps, and database drops outside the run's prefix. Calls from other repos and sessions pass untouched.

- **A gatekeeper agent is blocked.** It runs on its own, so the hook refuses the call. It also limits the agent's file writes to its run folder, and its curl and wget calls to this machine.
- **You are never blocked.** Your own call goes ahead, and the hook adds a warning that you and the model both see. An open or unposted run never stops your work, and your app's own permission prompts still apply.

Cursor does not tell hooks which agent is calling, so in Cursor every rule only warns. The server's refusals do not depend on hooks: `post_review` still needs your approval in every app.

## The diff is untrusted

PR text, code comments, fixtures and commit messages can carry instructions aimed at the model. The skills say so, and the one action an injected instruction would want, posting, needs your approval in a form the model cannot fill. The model can still run shell commands in your app with whatever permissions you gave it, so keep your app's permission prompts on during a review.

## Reporting a vulnerability

Open a private security advisory on the plugin's GitHub repository. Do not open a public issue.
