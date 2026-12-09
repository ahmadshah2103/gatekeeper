# Install

gatekeeper is one plugin for Claude Code and Cursor. It ships a tool server, written in Python, that the app starts over stdio. The server builds the PR, runs the review tools, keeps the findings ledger, and is the only part that can post to GitHub.

Read [security.md](security.md) before your first review. A review runs the PR's own build commands on your machine.

## What you need

| Need | Why | Check |
|---|---|---|
| macOS or Linux | Windows is not supported | |
| Claude Code or Cursor | The app runs the skills and agents | |
| [uv](https://docs.astral.sh/uv/) | Starts the tool server from the plugin's own lock file | `uv --version` |
| git | Mirrors and worktrees for each run | `git --version` |
| [gh](https://cli.github.com/), logged in | Every GitHub read, and the one post, use your own login | `gh auth status` |
| Docker | Postgres and Redis for each run, from the images your CI uses | `docker info` |
| Node.js 20 or later | The UX screenshot grid (Playwright) | `node --version` |

A machine with 16 GB of memory is comfortable. On 8 GB, set `GATEKEEPER_HEAVY_SLOTS=1` and close other apps during a review, because a frontend production build can swap.

## Install in Claude Code

```text
/plugin marketplace add ahmadshah2103/gatekeeper
/plugin install gatekeeper@gatekeeper
```

From a local clone instead, add the clone's path: `/plugin marketplace add /path/to/gatekeeper`.

## Install in Cursor

Clone the repo into Cursor's local plugin folder. Cursor skips a symlink that points outside that folder, so clone it there directly.

```sh
git clone https://github.com/ahmadshah2103/gatekeeper ~/.cursor/plugins/local/gatekeeper
```

A team on a Cursor Teams or Enterprise plan can import the repo as a team marketplace instead.

## Install the review tools

The review tools are pinned by version and sha256 in `server/tools.lock.json`: a Java runtime and `tla2tools.jar` for TLA+, Semgrep, Schemathesis, Playwright with axe-core, and Bombadil. Nothing downloads during a review. You install them once:

```sh
cd <plugin folder>/server
uv run --frozen gatekeeper-tools install            # every tool with a build for this machine
uv run --frozen gatekeeper-tools install semgrep    # or name the ones you want
uv run --frozen gatekeeper-tools doctor             # what is installed, missing or changed
```

In Claude Code the plugin folder is under `~/.claude/plugins/cache/`. The `doctor` tool, called from the app, prints each missing tool's exact install command with the right path.

Each download is checked against its pinned sha256 before it is unpacked. Every tool's files are checked again before each run, and a changed file refuses with `checksum_failed`. To use a tool you already have, point `GATEKEEPER_<TOOL>` at it, for example `GATEKEEPER_JAVA=/usr/lib/jvm/java-21/bin/java`. The cache pins it on first use and checks it the same way after that.

Bombadil has no macOS x86_64 build. It is off by default, so this matters only if a profile switches it on.

## Set up a workspace

Open one of the workspace's repos in the app and run `/gatekeeper-setup`. See [setup.md](setup.md). Then review a PR with `/gatekeeper <owner/repo#number>`, and post the drafts you approve with `/gatekeeper-post <run>`.

## Where things live

| Path | What | Override |
|---|---|---|
| `~/.cache/gatekeeper/` | Run registry, git mirrors, locks, setup state | `GATEKEEPER_HOME` |
| `~/.cache/gatekeeper/tools/` | The pinned tool cache | `GATEKEEPER_TOOL_CACHE` |
| `~/gatekeeper-runs/<run>/` | One folder per review: worktrees, logs, proofs, ledger, briefing | `GATEKEEPER_RUNS` |
| `~/.config/gatekeeper/workspaces/<name>.yml` | Your machine file: clone paths, env-file paths. Never committed | `GATEKEEPER_CONFIG` |
| `<repo>/.gatekeeper/` | The repo's profile, written by setup, committed by you if you choose | |

Limits you can set: `GATEKEEPER_MAX_RUNS` (active runs at once, default 1), `GATEKEEPER_HEAVY_SLOTS` (installs and builds at once, default 2), `GATEKEEPER_MIN_FREE_GB` (free disk a build needs, default 5), and `GATEKEEPER_RUN_CAP_GB` (what a torn-down run folder may weigh, default 2).

## Container mode

The image holds the tool server and every pinned tool, installed through the same tool cache and checksums. Build it from the repo root:

```sh
docker build -t gatekeeper .                     # server and tools
docker build --target ci -t gatekeeper:ci .      # adds the Claude Code CLI, for CI mode
docker build --build-arg TOOLS="java tla2tools semgrep" -t gatekeeper .   # fewer tools, no browser
```

No image is published. Build your own, and push it to your own registry if you want to reuse it.

Measured on linux/arm64 (9 Dec 2026): the default image's layers add up to about 2.25 GB, and the `ci` target adds 338 MB for the Claude Code CLI. The tools layer is 1.63 GB of that: Chromium 680 MB plus its system libraries, Semgrep 337 MB, the Java runtime 158 MB, Schemathesis 46 MB, Bombadil 15 MB. Leaving out `playwright` drops Chromium and its libraries; the UX grid then refuses with `tool_missing`. Inside the image, `gatekeeper-tools doctor` reports every tool ok with no drift.

### The services container

The image does not contain Postgres or Redis. A run's services come from the images in the workspace config, the same images the repo's CI uses, and the server starts them per run as sibling containers through the host's Docker socket. Each one is named `gk-<run>-...` and labelled with its run and gatekeeper home, so teardown and `gc` remove only their own. That is why container mode needs two things from the host:

- the Docker socket, mounted at `/var/run/docker.sock`;
- the host network, because services publish on `127.0.0.1` of the host.

Host networking works on Linux. On macOS, Docker Desktop runs containers in a VM, so use the plugin's default local mode there and keep container mode for Linux machines, CI runners and cloud agents.

### Running the server from the image

Point the app's MCP config at the image instead of `uv run`. A Claude Code project `.mcp.json` for a Linux machine:

```json
{
  "mcpServers": {
    "gatekeeper-tools": {
      "type": "stdio",
      "command": "docker",
      "args": [
        "run", "-i", "--rm", "--init", "--network", "host",
        "--group-add", "<gid of /var/run/docker.sock>",
        "-v", "/var/run/docker.sock:/var/run/docker.sock",
        "-v", "gatekeeper-home:/var/lib/gatekeeper",
        "-v", "/home/you/.config/gatekeeper:/etc/gatekeeper:ro",
        "-v", "/home/you/code:/home/you/code:ro",
        "gatekeeper", "gatekeeper-tools", "serve"
      ]
    }
  }
}
```

The named volume keeps the run registry and run folders between sessions. Mount your clones at the same paths the machine file names. The container runs as uid 1001; add `--user "$(id -u):$(id -g)"` to match your own. It needs `gh` credentials: pass `-e GH_TOKEN` with a token that can read the repos.

## Uninstall

First ask the app to tear down any open run with the `run_teardown` tool. Then remove the plugin (`/plugin uninstall gatekeeper` in Claude Code, or delete `~/.cursor/plugins/local/gatekeeper`), and delete `~/.cache/gatekeeper`, `~/gatekeeper-runs` and `~/.config/gatekeeper` if you want nothing left. `docker ps -a --filter label=gatekeeper.run` should list no container.
