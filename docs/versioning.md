# Versioning

## One version

The plugin, its tool server and its container image share one version number. It is written in five places, and `server/tests/test_release.py` fails when they disagree:

- `.claude-plugin/plugin.json` and `.cursor-plugin/plugin.json`
- `server/pyproject.toml`, `server/uv.lock` (`uv lock` updates it) and `server/gatekeeper_tools/__init__.py`

The `ping` tool returns it, so a session can say which server it runs. An image you build should be tagged with it.

## What a number means

Versions follow [Semantic Versioning](https://semver.org/). These are the public surfaces a change is measured against:

| Surface | Where it is defined |
|---|---|
| Commands | `/gatekeeper`, `/gatekeeper-setup`, `/gatekeeper-post` and their arguments |
| Tool contract | Tool names, their inputs, the `ToolResult` shape, and refusal codes |
| Profile format | `config.yml` (`version: 1`), `setup.lock.json` (`version: 1`), the machine file, `learned/` |
| Adapter interface | `adapters/base.py`, the `gatekeeper.adapters` entry point group, the contract kit |
| CI artifact | `manifest.json` (`format: 1`) and the folder layout in [ci-mode.md](ci-mode.md) |
| Severity profiles and the verdict | `reference/` and the verdict rules |

From 1.0:

- **Major**: a surface changes in a way an existing profile, adapter, script or artifact cannot follow. A profile format change also raises its own `version` field, and `/gatekeeper-setup --update` moves a profile across.
- **Minor**: something is added that old inputs keep working with: a tool, a refusal code, an adapter, a config field with a default, a newer pinned tool in `tools.lock.json`. A tool bump is minor even when it finds more, because findings may change.
- **Patch**: a fix that changes no surface.

Before 1.0, any minor version may break a surface. The release notes say which and how to move.

## Pinned tools

`server/tools.lock.json` pins every outside tool by version, URL and sha256, and `server/uv.lock` pins the server's Python dependencies with hashes. A release changes them only on purpose, and its notes list each change. After an update, `gatekeeper-tools doctor` reports a cached tool the lock no longer names, and `gatekeeper-tools install` fetches the new pin.

## Releasing

A release is a git tag `v<version>` on `main` with release notes. Publishing is outward, so it waits on the owner: nothing is tagged, listed on a marketplace or pushed to an image registry without them. The steps:

1. Raise the version in the five places above and run `uv lock`.
2. Run the full CI: lint, tests, generated agents, the purity lint, and both manifest validators.
3. Build the image (`docker build -t gatekeeper:<version> .`) and run `docker run --rm gatekeeper:<version> gatekeeper-tools doctor`.
4. Tag, write the notes, and update the marketplace listing.

Only the newest minor version gets fixes.
