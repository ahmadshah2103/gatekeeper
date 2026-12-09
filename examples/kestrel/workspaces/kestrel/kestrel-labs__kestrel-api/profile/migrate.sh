#!/bin/sh
# PLACEHOLDER. Replace with your repo's own migrate step.
# The build runs this from the repo's worktree with PGDATABASE (and DATABASE_URL) naming the run's scratch database.
# It must be safe to run on an empty database and must fail loudly (non-zero exit) on any error.
set -eu
uv run alembic upgrade head
