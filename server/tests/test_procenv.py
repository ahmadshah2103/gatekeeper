"""The env a workspace command gets. procenv.build is the one interface every command-running tool uses."""

import os

import pytest
import yaml

from gatekeeper_tools import procenv
from gatekeeper_tools.config import load_workspace
from gatekeeper_tools.model import Refused


@pytest.fixture
def ws(env, monkeypatch):
	for key, value in env.vars.items():
		monkeypatch.setenv(key, value)

	def load(change=None):
		env.save()
		if change:
			path = env.config_path("api")
			data = yaml.safe_load(path.read_text())
			change(data["apps"]["backend"]["build"])
			path.write_text(yaml.safe_dump(data))
		workspace = load_workspace("acme")
		return workspace, workspace.repo("acme/api")

	return load


def build(workspace, profile, env, **ctx):
	base = procenv.static_ctx(profile, env.root / "clones" / "api", "backend")
	return procenv.build(workspace, profile, "backend", {**base, **ctx}, strict=False)


def test_later_sources_win_and_shell_env_does_not_leak(ws, env, monkeypatch):
	monkeypatch.setenv("PERSONAL_TOKEN", "do-not-pass")
	(env.root / "clones/api/.env.example").write_text("A=from_example\nB=\nC=from_example\n")
	secret = env.root / "api.env"
	secret.write_text("export C='from_person'\n")
	secret.chmod(0o600)
	env.machine["env_files"] = {"acme/api": str(secret)}
	workspace, profile = ws(lambda b: b.update(env_files=[".env.example"], env={"D": "${RUN_DB}"}))
	out = build(workspace, profile, env, RUN_DB="gk_x_main")
	assert (out["A"], out["B"], out["C"], out["D"]) == ("from_example", "", "from_person", "gk_x_main")
	assert "PERSONAL_TOKEN" not in out and out["PATH"] == os.environ["PATH"]


def test_fill_empty_gives_placeholders_and_urls_point_nowhere(ws, env):
	(env.root / "clones/api/.env.example").write_text("API_KEY=\nSTORAGE_URL=\nKEPT=1\n")
	workspace, profile = ws(lambda b: b.update(env_files=[".env.example"], fill_empty=True))
	out = build(workspace, profile, env)
	assert out["API_KEY"] == procenv.PLACEHOLDER and len(out["API_KEY"]) >= 32
	assert out["STORAGE_URL"].startswith("http://127.0.0.1:9/")
	assert out["KEPT"] == "1"


def test_run_secret_is_long_and_fresh(ws, env):
	workspace, profile = ws(lambda b: b.update(env={"JWT_SECRET": "${RUN_SECRET}"}))
	first, second = build(workspace, profile, env)["JWT_SECRET"], build(workspace, profile, env)["JWT_SECRET"]
	assert len(first) >= 32 and first != second


def test_missing_committed_env_file_refuses(ws, env):
	workspace, profile = ws(lambda b: b.update(env_files=["nope.env"]))
	with pytest.raises(Refused) as exc:
		build(workspace, profile, env)
	assert exc.value.refusal.code == "bad_config"


def test_strict_substitution_refuses_a_missing_value(ws, env):
	workspace, profile = ws(lambda b: b.update(env={"D": "${RUN_DB}"}))
	with pytest.raises(Refused):
		procenv.build(workspace, profile, "backend", procenv.static_ctx(profile, env.root, "backend"), strict=True)
