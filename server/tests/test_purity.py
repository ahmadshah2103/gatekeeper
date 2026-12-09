"""The purity lint finds a workspace name in the core, with terms taken from the machine's config, not from the repo."""

import os
import subprocess
import sys
from pathlib import Path

LINT = Path(__file__).parent.parent.parent / "scripts" / "purity_lint.py"


def lint(root: Path, config: Path, **extra) -> subprocess.CompletedProcess:
	env = {**os.environ, "GATEKEEPER_CONFIG": str(config), "GATEKEEPER_PURITY_TERMS": "", **extra}
	return subprocess.run([sys.executable, str(LINT), str(root)], env=env, capture_output=True, text=True, check=False)


def test_core_naming_a_configured_workspace_fails(tmp_path):
	config = tmp_path / "config" / "workspaces"
	(config / "globex" / "globexco__billing-api").mkdir(parents=True)
	(config / "globex.yml").write_text("repos: {globexco/billing-api: /x}\n")
	(config / "globex" / "globexco__billing-api" / "config.yml").write_text(
		"name: bill\napps: {api: {actors: {roles: {owner: {login: owner@staging.globex.test}}}}}\n"
	)
	core = tmp_path / "repo" / "server" / "gatekeeper_tools"
	core.mkdir(parents=True)
	(core / "ok.py").write_text("x = 'generic'\n")
	assert lint(tmp_path / "repo", tmp_path / "config").returncode == 0
	(core / "bad.py").write_text("x = 1\nURL = 'https://staging.GLOBEX.test/billing-api'\n")
	out = lint(tmp_path / "repo", tmp_path / "config")
	assert out.returncode == 1
	assert out.stdout == "server/gatekeeper_tools/bad.py:2: names 'staging.GLOBEX.test'\n"


def test_ci_terms_come_from_the_environment(tmp_path):
	(tmp_path / "repo" / "skills").mkdir(parents=True)
	(tmp_path / "repo" / "skills" / "SKILL.md").write_text("Review Initech PRs.\n")
	assert lint(tmp_path / "repo", tmp_path / "none", GATEKEEPER_PURITY_TERMS="initech").returncode == 1
	(tmp_path / "repo" / "skills" / "SKILL.md").write_text("Review PRs.\n")
	assert lint(tmp_path / "repo", tmp_path / "none", GATEKEEPER_PURITY_TERMS="initech").returncode == 0


def test_sanitized_examples_are_scanned_too(tmp_path):
	examples = tmp_path / "repo" / "examples" / "demo"
	examples.mkdir(parents=True)
	(examples / "config.yml").write_text("repo: initech/api\n")
	out = lint(tmp_path / "repo", tmp_path / "none", GATEKEEPER_PURITY_TERMS="initech")
	assert out.returncode == 1 and out.stdout == "examples/demo/config.yml:1: names 'initech'\n"
