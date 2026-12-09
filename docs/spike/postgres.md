# Postgres route spike results

Phase 0 unit P0-3 picked how a review run gets Postgres and Redis on a developer Mac.

## Measured on this Mac

The machine is an arm64 Mac with 8 GB of RAM. Docker Desktop's VM has 2.3 GB and 3 CPUs.

| Route | PostGIS | pgvector | Notes |
|---|---|---|---|
| Homebrew `postgresql@17` | no | yes | PostGIS is not installed |
| Container `postgis/postgis:17-3.5` | yes, 17.5 | no | amd64 only, runs emulated on arm64 |
| Container `redis:7` | | | arm64 native |

At idle, Postgres used 55.5 MiB and Redis used 9.2 MiB (`docker stats`, 5 s after start). The limit in the plan was 1.5 GB, so the services fit.

## Decision

Take the service images from the workspace's own CI files, not from a fixed image in the plugin. A fixed image with every extension would differ from CI and would still miss the next workspace's extension.

- `/gatekeeper-setup` reads the CI `services:` blocks and saves each image with its digest in the workspace profile.
- The tool server starts those images with run-scoped names and ports. A local server stays the fallback when Docker is missing, as the design plan says.
- The emulated amd64 image will make migrations slower than native. This is a guess. Phase 1 measures it during the first real build.
