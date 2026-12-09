import json
import os
import shutil
from pathlib import Path

import pytest
from mcp.client.client import Client, StdioServerParameters

SERVER_DIR = Path(__file__).parent.parent
SHA = {name: (name * 40)[:40] for name in "abcdef0123456789"}


def pr(head: str, base: str = "0") -> dict:
	return {"head_sha": SHA[head], "base_sha": SHA[base], "head_ref": "feature", "base_ref": "main", "author": "dev"}


EXAMPLES = SERVER_DIR.parent / "examples"


class Env:
	"""An isolated machine: its own registry, run folders, config, and fixture GitHub, served by the real stdio server.

	It starts with the `acme` example workspace cloned into `root/clones/`, so tests can edit a copy.
	"""

	def __init__(self, root: Path):
		self.root = root
		self.github = {"prs": {}, "compares": {}, "commit_files": {}}
		self.vars = {
			"GATEKEEPER_HOME": str(root / "home"),
			"GATEKEEPER_RUNS": str(root / "runs"),
			"GATEKEEPER_CONFIG": str(root / "config"),
			"GATEKEEPER_GITHUB_FIXTURE": str(root / "github.json"),
			"GATEKEEPER_MAX_RUNS": "1",
		}
		for repo in ("api", "web"):
			shutil.copytree(EXAMPLES / "acme" / repo, root / "clones" / repo)
		self.machine = {"repos": {"acme/api": str(root / "clones/api"), "acme/web": str(root / "clones/web")}}

	def config_path(self, repo: str) -> Path:
		return self.root / "clones" / repo / ".gatekeeper" / "config.yml"

	def save(self):
		(self.root / "github.json").write_text(json.dumps(self.github))
		workspaces = self.root / "config" / "workspaces"
		workspaces.mkdir(parents=True, exist_ok=True)
		(workspaces / "acme.yml").write_text(json.dumps(self.machine))

	async def call(self, tool: str, args: dict, **options) -> dict:
		self.save()
		params = StdioServerParameters(
			command="uv",
			args=["run", "--quiet", "--frozen", "--project", str(SERVER_DIR), "gatekeeper-tools", "serve"],
			env={**os.environ, **self.vars},
		)
		async with Client(params, **options) as client:
			result = await client.call_tool(tool, args)
		return result.structured_content or json.loads(result.content[0].text)


@pytest.fixture
def env(tmp_path):
	yield Env(tmp_path)
	shutil.rmtree(tmp_path, ignore_errors=True)
