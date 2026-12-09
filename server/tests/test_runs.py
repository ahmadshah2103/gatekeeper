import asyncio

from conftest import SHA, pr

API = {"repo": "acme/api", "number": 142}
WEB = {"repo": "acme/web", "number": 77}


async def test_run_create_records_heads_and_derives_names(env):
	env.github["prs"]["acme/api#142"] = pr("a")
	env.github["prs"]["acme/web#77"] = pr("b")
	out = await env.call("run_create", {"workspace": "acme", "prs": [API, WEB]})
	assert out["ok"], out
	data = out["data"]
	assert data["run"] == "acme-api142-web77-r1"
	assert [p["head_sha"] for p in data["prs"]] == [SHA["a"], SHA["b"]]
	assert data["db_prefix"].startswith("gk_") and len(data["db_prefix"]) == 12
	assert data["ports"][1] - data["ports"][0] == 19


async def test_concurrent_runs_get_disjoint_ports_and_prefixes(env):
	env.vars["GATEKEEPER_MAX_RUNS"] = "2"
	env.github["prs"]["acme/api#1"] = pr("a")
	env.github["prs"]["acme/api#2"] = pr("b")
	one, two = await asyncio.gather(
		env.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}]}),
		env.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 2}]}),
	)
	assert one["ok"] and two["ok"], (one, two)
	ranges = [range(o["data"]["ports"][0], o["data"]["ports"][1] + 1) for o in (one, two)]
	assert not set(ranges[0]) & set(ranges[1])
	assert one["data"]["db_prefix"] != two["data"]["db_prefix"]


async def test_run_limit_refuses_with_busy(env):
	env.github["prs"]["acme/api#1"] = pr("a")
	env.github["prs"]["acme/api#2"] = pr("b")
	assert (await env.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}]}))["ok"]
	out = await env.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 2}]})
	assert out["ok"] is False and out["refusal"]["code"] == "busy"


async def test_run_whose_folder_is_gone_is_stale_and_frees_its_slot(env):
	env.github["prs"]["acme/api#142"] = pr("a")
	first = await env.call("run_create", {"workspace": "acme", "prs": [API]})
	(env.root / "runs" / first["data"]["run"]).rmdir()
	second = await env.call("run_create", {"workspace": "acme", "prs": [API]})
	assert second["ok"], second
	assert second["data"]["run"] == "acme-api142-r2"


async def test_unreadable_pr_refuses(env):
	out = await env.call("run_create", {"workspace": "acme", "prs": [API]})
	assert out["ok"] is False and out["refusal"]["code"] == "unreadable"


async def test_bad_repo_slug_refuses_as_bad_input(env):
	out = await env.call("run_create", {"workspace": "acme", "prs": [{"repo": "not a slug", "number": 1}]})
	assert out["ok"] is False and out["refusal"]["code"] == "bad_input"


async def start(env, head="a"):
	env.github["prs"]["acme/api#142"] = pr(head)
	out = await env.call("run_create", {"workspace": "acme", "prs": [API]})
	return out["data"]["run"]


def move(env, new_head, status="ahead", commits=(), files=(), commit_files=None):
	env.github["prs"]["acme/api#142"] = pr(new_head)
	env.github["compares"][f"acme/api:{SHA['a']}...{SHA[new_head]}"] = {
		"status": status,
		"commits": [{"sha": SHA[c], "parents": p} for c, p in commits],
		"files": [{"path": f, "changes": n} for f, n in files],
	}
	for sha, stats in (commit_files or {}).items():
		env.github["commit_files"][f"acme/api:{SHA[sha]}"] = [{"path": f, "changes": n} for f, n in stats]


async def delta_after(env, run):
	out = await env.call("head_check", {"run": run})
	assert out["ok"], out
	return out["data"]["delta"], out["data"]["prs"]["acme/api#142"]


async def test_head_check_same_head(env):
	run = await start(env)
	assert (await delta_after(env, run))[0] == "same_head"


async def test_head_check_merge_only(env):
	run = await start(env)
	move(env, "c", commits=[("c", 2)], files=[("app/a.py", 500)])
	assert (await delta_after(env, run))[0] == "merge_only"


async def test_head_check_small_push_ignores_tests(env):
	run = await start(env)
	move(env, "c", commits=[("c", 1)], files=[("app/a.py", 40), ("tests/test_a.py", 900)])
	delta, stats = await delta_after(env, run)
	assert delta == "small_push" and stats["non_test_lines"] == 40


async def test_head_check_mixed_counts_only_own_commits(env):
	run = await start(env)
	move(env, "d", commits=[("c", 2), ("d", 1)], files=[("app/a.py", 5000)], commit_files={"d": [("app/b.py", 30)]})
	delta, stats = await delta_after(env, run)
	assert delta == "mixed" and stats["non_test_lines"] == 30


async def test_head_check_large_push_is_full(env):
	run = await start(env)
	move(env, "c", commits=[("c", 1)], files=[("app/a.py", 101)])
	assert (await delta_after(env, run))[0] == "full"


async def test_head_check_too_many_files_is_full(env):
	run = await start(env)
	move(env, "c", commits=[("c", 1)], files=[(f"app/f{i}.py", 1) for i in range(9)])
	assert (await delta_after(env, run))[0] == "full"


async def test_head_check_force_push_is_full(env):
	run = await start(env)
	move(env, "c", status="diverged", commits=[("c", 1)], files=[("app/a.py", 1)])
	delta, stats = await delta_after(env, run)
	assert delta == "full" and "force-push" in stats["reason"]


async def test_head_check_counts_checkpoints(env):
	run = await start(env)
	first = await env.call("head_check", {"run": run})
	second = await env.call("head_check", {"run": run})
	assert (first["data"]["checkpoint"], second["data"]["checkpoint"]) == (2, 3)


async def test_unknown_run_refuses(env):
	out = await env.call("head_check", {"run": "acme-api142-r9"})
	assert out["ok"] is False and out["refusal"]["code"] == "not_found"


async def test_run_skips_a_port_block_another_program_listens_on(env):
	import socket

	env.github["prs"]["acme/api#1"] = pr("a")
	with socket.socket() as other:
		other.bind(("127.0.0.1", 20005))
		other.listen()
		out = await env.call("run_create", {"workspace": "acme", "prs": [{"repo": "acme/api", "number": 1}]})
	assert out["data"]["ports"][0] == 20020, out
