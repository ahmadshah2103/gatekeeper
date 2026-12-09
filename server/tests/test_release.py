"""One version names the plugin, its server and its image, per docs/versioning.md."""

import json
import re
import tomllib
from pathlib import Path

from gatekeeper_tools import __version__

ROOT = Path(__file__).parent.parent.parent


def test_every_manifest_names_the_same_version():
	lock = (ROOT / "server" / "uv.lock").read_text()
	versions = {
		".claude-plugin/plugin.json": json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())["version"],
		".cursor-plugin/plugin.json": json.loads((ROOT / ".cursor-plugin" / "plugin.json").read_text())["version"],
		"server/pyproject.toml": tomllib.loads((ROOT / "server" / "pyproject.toml").read_text())["project"]["version"],
		"server/uv.lock": re.search(r'name = "gatekeeper-tools"\nversion = "([^"]+)"', lock)[1],
		"gatekeeper_tools.__version__": __version__,
	}
	assert len(set(versions.values())) == 1, versions
