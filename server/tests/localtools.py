"""The outside tools this machine already has, handed to the server as GATEKEEPER_<TOOL> overrides.

The server finds tools only through its cache. Tests run on a fresh gatekeeper home, so the real-tool tests point the
cache at what is installed here instead: a GATEKEEPER_<TOOL> already set wins, then PATH and the plugin's own
`assets/node` install. A test that needs a tool skips, naming the variable to set, when it is not found.
"""

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from gatekeeper_tools import toolbin, toolcache

PATH_NAMES = {"semgrep": "semgrep", "schemathesis": "st", "bombadil": "bombadil", "java": "java"}


def _find(tool: str) -> Path | None:
	if raw := os.environ.get(toolcache.override_var(tool)):
		return Path(raw)
	if tool == "playwright":
		modules = toolbin.NODE_DIR / "node_modules"
		return modules if all((modules / pkg / "package.json").is_file() for pkg in ("playwright", "axe-core")) else None
	hit = shutil.which(PATH_NAMES[tool]) if tool in PATH_NAMES else None
	if hit and tool == "java" and subprocess.run([hit, "-version"], capture_output=True, check=False).returncode != 0:
		return None  # the macOS stub
	return Path(hit) if hit else None


FOUND = {tool: path for tool in toolcache.lock() if (path := _find(tool))}
NODE = shutil.which("node")
CHROMIUM = toolcache.chromium(Path(NODE) if NODE else None, FOUND.get("playwright"))


def overrides() -> dict[str, str]:
	return {toolcache.override_var(tool): str(path) for tool, path in FOUND.items()}


def needs(*tools: str):
	have = {*FOUND, *(("node",) if NODE else ()), *(("chromium",) if CHROMIUM else ())}
	how = {"node": "node on PATH", "chromium": "Playwright's Chromium"}
	missing = [how.get(t, f"{t} ({toolcache.override_var(t)})") for t in tools if t not in have]
	return pytest.mark.skipif(bool(missing), reason=f"not found here: {', '.join(missing)}")


def _setenv(env, monkeypatch, key: str, value: str) -> None:
	env.vars[key] = value
	monkeypatch.setenv(key, value)


def pin_then_tamper(env, monkeypatch, tool: str) -> None:
	"""Point the tool at a stand-in, let the cache pin it as the server does on first use, then change the stand-in."""
	fake = env.root / "fakes" / tool
	fake.parent.mkdir(exist_ok=True)
	if tool == "playwright":
		fake.mkdir()
	target = fake / "package.json" if tool == "playwright" else fake
	target.write_text("#!/bin/sh\nexit 0\n")
	target.chmod(0o755)
	_setenv(env, monkeypatch, "GATEKEEPER_HOME", env.vars["GATEKEEPER_HOME"])
	_setenv(env, monkeypatch, toolcache.override_var(tool), str(fake))
	toolcache.require(tool)
	target.write_text(target.read_text() + "# tampered\n")


def cache_fakes(env, monkeypatch, tools: list[str]) -> dict[str, Path]:
	"""Install stand-ins for the tools into the server's cache, from file:// downloads that a test lock names."""
	pins = json.loads(toolcache.lock_path().read_text())["tools"]
	for tool in tools:
		data = b"#!/bin/sh\nexit 0\n"
		published = env.root / "published" / tool
		published.parent.mkdir(exist_ok=True)
		published.write_bytes(data)
		download = {"url": published.as_uri(), "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
		pins[tool] = {"kind": "file", "version": "0-test", "license": "MIT", "entry": tool, "platforms": {"any": download}}
	lock = env.root / "tools.lock.json"
	lock.write_text(json.dumps({"tools": pins}))
	_setenv(env, monkeypatch, "GATEKEEPER_HOME", env.vars["GATEKEEPER_HOME"])
	_setenv(env, monkeypatch, "GATEKEEPER_TOOLS_LOCK", str(lock))
	for tool in tools:
		env.vars.pop(toolcache.override_var(tool), None)
		monkeypatch.delenv(toolcache.override_var(tool), raising=False)
		toolcache.install(tool)
	return {tool: toolcache.require(tool) for tool in tools}
