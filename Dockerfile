# syntax=docker/dockerfile:1
# Container mode: the gatekeeper tool server and every pinned tool in one image.
#
#   docker build -t gatekeeper .                  server and tools (the default target)
#   docker build --target ci -t gatekeeper:ci .   adds the Claude Code CLI, for the GitHub Action under action/
#   docker build --build-arg TOOLS="java tla2tools semgrep" -t gatekeeper .   only some tools, no browser
#
# Tools come from server/tools.lock.json through the tool cache, so each download is checked against its pinned
# sha256 before it is unpacked. Run services (Postgres, Redis) are not in the image: the server starts them per run
# as sibling containers through the host's Docker socket. See docs/install.md and docs/security.md.

FROM ghcr.io/astral-sh/uv:0.12.10@sha256:2bb3ebca0a796a155094a27773d290c4b074572e6107f171d88d086682fd2500 AS uv
FROM docker:29-cli@sha256:f65e9c50deb9606383e317aabf6ea5336a5e81721ff038de7ec988b998a6336c AS docker

FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb AS server
ARG TARGETARCH
ARG TOOLS=""
ENV GATEKEEPER_HOME=/var/lib/gatekeeper \
    GATEKEEPER_RUNS=/var/lib/gatekeeper/runs \
    GATEKEEPER_CONFIG=/etc/gatekeeper \
    GATEKEEPER_TOOL_CACHE=/opt/gatekeeper-tools \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
    UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_LINK_MODE=copy

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl git procps \
 && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /uvx /usr/local/bin/
COPY --from=docker /usr/local/bin/docker /usr/local/bin/docker

# gh 2.86.0, checked against the release's published sha256.
RUN set -eu; \
    case "$TARGETARCH" in \
      amd64) sum=f3b08bd6a28420cc2229b0a1a687fa25f2b838d3f04b297414c1041ca68103c7 ;; \
      arm64) sum=83cf7a7962ea9dfcc2c123666695792916a87af32cba5f1f6e585db08fa57547 ;; \
      *) echo "no gh build for $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /tmp/gh.tgz "https://github.com/cli/cli/releases/download/v2.86.0/gh_2.86.0_linux_${TARGETARCH}.tar.gz"; \
    echo "$sum  /tmp/gh.tgz" | sha256sum -c -; \
    tar -xzf /tmp/gh.tgz -C /tmp; mv /tmp/gh_2.86.0_linux_${TARGETARCH}/bin/gh /usr/local/bin/gh; rm -rf /tmp/gh*

WORKDIR /opt/gatekeeper
COPY server/pyproject.toml server/uv.lock server/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv python install 3.12 && uv sync --frozen --no-dev --no-install-project --project server
COPY . .
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --project server \
 && ln -s /opt/gatekeeper/server/.venv/bin/gatekeeper-tools /usr/local/bin/gatekeeper-tools

# The pinned tools. Chromium's system libraries come from the pinned Playwright's own list.
RUN --mount=type=cache,target=/root/.cache/uv --mount=type=cache,target=/root/.npm \
    gatekeeper-tools install $TOOLS \
 && if [ -d "$GATEKEEPER_TOOL_CACHE/playwright" ]; then \
      node "$GATEKEEPER_TOOL_CACHE"/playwright/*/node_modules/playwright/cli.js install-deps chromium \
      && rm -rf /var/lib/apt/lists/*; \
    fi

# Runs as uid 1001, the GitHub-hosted runner's user, so files in mounted folders stay the runner's.
RUN useradd --uid 1001 --create-home gatekeeper \
 && mkdir -p "$GATEKEEPER_HOME" "$GATEKEEPER_CONFIG/workspaces" \
 && chown -R gatekeeper "$GATEKEEPER_HOME" "$GATEKEEPER_CONFIG"
# `uv run` in the plugin's .mcp.json uses the venv built above and never syncs the dev group at start-up.
ENV UV_NO_SYNC=1 UV_PYTHON_DOWNLOADS=never
USER gatekeeper
CMD ["gatekeeper-tools", "serve"]

FROM server AS ci
USER root
RUN --mount=type=cache,target=/root/.npm \
    npm install -g --no-audit --no-fund @anthropic-ai/claude-code@2.1.318 \
 && ln -s /opt/gatekeeper/action/entrypoint.sh /usr/local/bin/gatekeeper-ci
USER gatekeeper
CMD ["gatekeeper-ci"]

FROM server
