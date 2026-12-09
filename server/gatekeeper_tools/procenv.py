"""The environment a workspace command runs with. Env files load by path into the child process only.

Order, later wins: a minimal base (never the person's whole shell), the repo's committed example env files, the
person's own env files, then `build.env` with substitutions resolved. Nothing here logs a value.
"""

import os
import re
import secrets
from pathlib import Path

from gatekeeper_tools.config import SUBSTITUTION, RepoProfile, Workspace
from gatekeeper_tools.model import RefusalCode, Refused

PLACEHOLDER = "gatekeeper-placeholder-value-for-review-builds"
# Port 9 is the discard port: nothing listens, so a call to a placeholder URL fails at once and never leaves the machine.
URL_PLACEHOLDER = "http://127.0.0.1:9/gatekeeper-placeholder"
URL_KEY = re.compile(r"(URL|URI|ENDPOINT|ORIGIN|HOST)$")


def placeholder(key: str) -> str:
	return URL_PLACEHOLDER if URL_KEY.search(key) else PLACEHOLDER
BASE_KEYS = ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR", "SHELL", "UV_CACHE_DIR", "XDG_CACHE_HOME")
LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def parse_env_file(path: Path) -> dict[str, str]:
	values: dict[str, str] = {}
	for raw in path.read_text().splitlines():
		if not raw.strip() or raw.lstrip().startswith("#"):
			continue
		match = LINE.match(raw)
		if not match:
			continue
		key, value = match.groups()
		if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
			value = value[1:-1]
		elif " #" in value:
			value = value.split(" #", 1)[0].rstrip()
		values[key] = value
	return values


def substitute(text: str, ctx: dict[str, str], strict: bool = True) -> str:
	"""Replace ${NAME} and ${NAME:arg}, e.g. ${URL:be} or ${SERVICE:redis}. With strict off, a missing value becomes empty."""

	def one(match: re.Match) -> str:
		name, arg = match.groups()
		key = f"{name}:{arg}" if arg else name
		if key in ctx:
			return ctx[key]
		if strict:
			raise Refused(RefusalCode.bad_config, f"${{{key}}} has no value here")
		return ""

	return SUBSTITUTION.sub(one, text)


def env_files(workspace: Workspace, repo: str, app: str) -> list[Path]:
	machine = workspace.machine.env_files
	return [machine[k] for k in (repo, f"{repo}:{app}") if k in machine]


def build(workspace: Workspace, profile: RepoProfile, app: str, ctx: dict[str, str], strict: bool = True) -> dict[str, str]:
	env = {k: os.environ[k] for k in BASE_KEYS if k in os.environ}
	build_cfg = profile.config.apps[app].build
	for rel in build_cfg.env_files:
		path = Path(ctx["REPO_DIR"]) / rel
		if not path.is_file():
			raise Refused(RefusalCode.bad_config, f"build.env_files names {rel}, which is not in the checkout")
		values = parse_env_file(path)
		env.update({k: (v or placeholder(k)) if build_cfg.fill_empty else v for k, v in values.items()})
	for path in env_files(workspace, profile.config.repo, app):
		env.update(parse_env_file(path))
	for key, value in build_cfg.env.items():
		env[key] = substitute(value, ctx, strict)
	return env


def static_ctx(profile: RepoProfile, checkout: Path, app: str) -> dict[str, str]:
	"""The substitutions known without a run. RUN_SECRET is fresh per call; a run keeps one for its life."""
	return {
		"RUN_SECRET": secrets.token_hex(24),
		"REPO_DIR": str(checkout),
		"APP_DIR": str(checkout / profile.config.apps[app].dir),
		"PROFILE_DIR": str(profile.profile_dir),
	}
