import json
import os

import pytest
import yaml
from conftest import pr


def edit(env, repo, change):
	path = env.config_path(repo)
	data = yaml.safe_load(path.read_text())
	change(data)
	path.write_text(yaml.safe_dump(data))


async def show(env):
	return await env.call("workspace_show", {"workspace": "acme"})


async def test_example_workspace_loads(env):
	out = await show(env)
	assert out["ok"], out
	assert out["data"]["repos"]["acme/api"]["apps"] == {"backend": "backend"}
	assert out["data"]["repos"]["acme/web"]["apps"] == {"frontend": "frontend"}
	api = out["data"]["repos"]["acme/api"]
	assert api["config"]["base_branch"]["default"] and api["config"]["apps"]["backend"]["role"] == "backend"
	assert api["profile_dir"].endswith("profile")


async def test_missing_workspace_file_points_to_setup(env):
	out = await env.call("workspace_show", {"workspace": "other"})
	assert out["refusal"]["code"] == "not_configured" and "/gatekeeper-setup" in out["summary"]


async def test_badly_formed_workspace_name_is_bad_input(env):
	out = await env.call("workspace_show", {"workspace": "Acme"})
	assert out["refusal"]["code"] == "bad_input"


async def test_repo_without_config_points_to_setup(env):
	env.config_path("web").unlink()
	out = await show(env)
	assert out["refusal"]["code"] == "not_configured"


async def test_literal_secret_is_refused_and_named(env):
	edit(env, "api", lambda d: d["apps"]["backend"]["build"]["env"].update(STRIPE_SECRET_KEY="rk_live_abc"))
	out = await show(env)
	assert out["refusal"]["code"] == "secret_in_config"
	assert "apps.backend.build.env.STRIPE_SECRET_KEY" in out["summary"]
	assert "rk_live_abc" not in out["summary"]


async def test_token_shaped_value_under_any_key_is_refused(env):
	edit(env, "api", lambda d: d["apps"]["backend"]["build"]["env"].update(NOTE="ghp_" + "a" * 36))
	out = await show(env)
	assert out["refusal"]["code"] == "secret_in_config"


async def test_url_with_password_is_refused(env):
	edit(env, "api", lambda d: d["apps"]["backend"]["build"]["env"].update(DB="postgres://u:hunter2@db/x"))
	out = await show(env)
	assert out["refusal"]["code"] == "secret_in_config"


async def test_substitution_for_a_secret_key_is_allowed(env):
	edit(env, "api", lambda d: d["apps"]["backend"]["build"]["env"].update(DB_PASSWORD="${RUN_DB}"))
	assert (await show(env))["ok"]


async def test_unknown_key_is_refused(env):
	edit(env, "api", lambda d: d.update(colour="blue"))
	out = await show(env)
	assert out["refusal"]["code"] == "bad_config" and "colour" in out["summary"]


async def test_unknown_substitution_is_refused(env):
	edit(env, "api", lambda d: d["apps"]["backend"]["build"]["processes"]["web"].update(cmd="serve --port ${PROT}"))
	out = await show(env)
	assert out["refusal"]["code"] == "bad_config" and "PROT" in out["summary"]


async def test_url_must_name_an_app(env):
	edit(env, "web", lambda d: d["apps"]["frontend"]["build"]["env"].update(VITE_API_ORIGIN="${URL:payments}"))
	out = await show(env)
	assert out["refusal"]["code"] == "bad_config" and "payments" in out["summary"]


async def test_free_actor_must_be_a_role(env):
	edit(env, "api", lambda d: d["apps"]["backend"]["actors"].update(free_actor="nobody"))
	out = await show(env)
	assert out["refusal"]["code"] == "bad_config" and "free_actor" in out["summary"]


async def test_gate_control_needs_a_free_actor(env):
	edit(env, "api", lambda d: d["apps"]["backend"]["actors"].pop("free_actor"))
	out = await show(env)
	assert out["refusal"]["code"] == "bad_config"


async def test_repo_with_backend_and_frontend_apps_loads(env):
	def both(d):
		d["apps"]["frontend"] = {"role": "frontend", "dir": "frontend", "build": {"processes": {"web": {"cmd": "npm run dev -- --port ${PORT}"}}, "env": {"API": "${URL:api.backend}"}}}

	edit(env, "api", both)
	out = await show(env)
	assert out["refusal"]["code"] == "bad_config" and "${URL:api}" in out["summary"], "a bare repo name is ambiguous once it has two apps"
	edit(env, "web", lambda d: d["apps"]["frontend"]["build"]["env"].update(VITE_API_ORIGIN="${URL:api.backend}"))
	out = await show(env)
	assert out["ok"], out
	assert out["data"]["repos"]["acme/api"]["apps"] == {"backend": "backend", "frontend": "frontend"}


async def test_pairing_with_a_repo_outside_the_workspace_is_refused(env):
	edit(env, "web", lambda d: d["pairs_with"].append({"repo": "acme/payments"}))
	out = await show(env)
	assert out["refusal"]["code"] == "bad_config" and "acme/payments" in out["summary"]


async def test_env_file_readable_by_others_is_refused(env):
	secret = env.root / "api.env"
	secret.write_text("X=1\n")
	os.chmod(secret, 0o644)
	env.machine["env_files"] = {"acme/api": str(secret)}
	out = await show(env)
	assert out["refusal"]["code"] == "bad_config" and "chmod 600" in out["summary"]
	os.chmod(secret, 0o600)
	assert (await show(env))["ok"]


async def test_unconfirmed_fields_are_listed(env):
	lock = {"version": 1, "fields": {
		"apps.backend.gates.control": {"status": "inferred", "source": "discovered", "evidence": "api/urls.py:12"},
		"base_branch.default": {"status": "confirmed", "source": "discovered"},
	}}
	(env.config_path("api").parent / "setup.lock.json").write_text(json.dumps(lock))
	out = await show(env)
	assert out["data"]["repos"]["acme/api"]["unconfirmed"] == ["apps.backend.gates.control"]


async def test_external_profiles_live_under_the_config_dir(env):
	target = env.root / "config" / "workspaces" / "acme"
	for repo in ("api", "web"):
		dest = target / f"acme__{repo}"
		dest.mkdir(parents=True)
		env.config_path(repo).rename(dest / "config.yml")
	env.machine["external_profiles"] = True
	assert (await show(env))["ok"]


async def test_run_create_refuses_a_repo_outside_the_workspace(env):
	env.github["prs"]["acme/payments#3"] = pr("a")
	out = await env.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/payments", "number": 3}]})
	assert out["refusal"]["code"] == "not_configured"


def test_service_substitution_must_name_a_service(env, monkeypatch):
	from gatekeeper_tools.config import load_workspace
	from gatekeeper_tools.model import Refused

	for key, value in env.vars.items():
		monkeypatch.setenv(key, value)
	path = env.config_path("api")
	text = path.read_text()
	path.write_text(text.replace("DATABASE_NAME: ${RUN_DB}", "DATABASE_NAME: ${RUN_DB}\n        REDIS_URL: redis://${SERVICE:redis}"))
	env.save()
	assert load_workspace("acme").repo("acme/api")
	path.write_text(text.replace("DATABASE_NAME: ${RUN_DB}", "DATABASE_NAME: ${RUN_DB}\n        REDIS_URL: redis://${SERVICE:memcached}"))
	with pytest.raises(Refused) as exc:
		load_workspace("acme")
	assert "${SERVICE:memcached}" in exc.value.refusal.reason


LIBRARY = {"role": "library", "dir": "server", "build": {"install": "uv sync --frozen", "build": "uv build"}}


def test_a_library_app_builds_and_serves_nothing():
	from pydantic import ValidationError

	from gatekeeper_tools.config import App

	assert App.model_validate(LIBRARY).build.processes == {}
	with pytest.raises(ValidationError, match="a backend app needs build.processes"):
		App.model_validate(LIBRARY | {"role": "backend"})
	server = {"build": LIBRARY["build"] | {"processes": {"web": {"cmd": "serve ${PORT}"}}}, "auth": {"kind": "none"}}
	with pytest.raises(ValidationError, match="a library app starts no server, so it cannot have build.processes, auth"):
		App.model_validate(LIBRARY | server)


def test_url_cannot_name_a_library_app(env, monkeypatch):
	from gatekeeper_tools.config import load_workspace
	from gatekeeper_tools.model import Refused

	for key, value in env.vars.items():
		monkeypatch.setenv(key, value)
	edit(env, "api", lambda d: d["apps"].update(backend=LIBRARY))
	env.save()
	with pytest.raises(Refused) as exc:
		load_workspace("acme")
	assert exc.value.refusal.code == "bad_config" and "${URL:api} names no app that serves" in exc.value.refusal.reason
