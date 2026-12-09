"""db_query: read-only SQL on a run database as the helper role, against a real Postgres container."""

from pathlib import Path

import pytest
from test_db import DOCKER, RUN, pg, ready  # noqa: F401 - pg is a fixture

from gatekeeper_tools import registry

pytestmark = pytest.mark.skipif(not DOCKER, reason="needs a running docker")


async def query(env, sql, **args):
	return await env.call("db_query", {"run": RUN, "repo": "acme/api", "sql": sql, **args})


async def test_db_query_reads_as_the_helper_role_caps_rows_and_refuses_writes(pg):  # noqa: F811
	await ready(pg)
	out = await query(pg, "SELECT id, plan FROM orgs ORDER BY id;", max_rows=2)
	assert out["ok"] and out["data"]["rows"] == 2 and out["data"]["truncated"], out
	result, statement = (Path(a["path"]) for a in out["artifacts"])
	assert result.read_text() == "id,plan\n1,free\n2,paid\n" and statement.read_text().startswith("SELECT id, plan")
	assert result.is_relative_to(registry.get(RUN).folder)
	who = await query(pg, "SELECT current_user")
	assert who["artifacts"][0]["preview"] == f"current_user\n{registry.get(RUN).db_prefix}ro\n", who
	plan = await query(pg, "EXPLAIN SELECT * FROM orgs WHERE plan = 'paid'")
	assert plan["ok"] and "Seq Scan on orgs" in plan["artifacts"][0]["preview"], plan
	write = await query(pg, "DELETE FROM orgs")
	assert write["refusal"]["code"] == "read_only" and "25006" in write["summary"], write
	escaped = await query(pg, "COMMIT; DELETE FROM orgs")
	assert escaped["refusal"]["code"] == "read_only" and "42501" in escaped["summary"], escaped
	count = await query(pg, "SELECT count(*) FROM orgs")
	assert count["artifacts"][0]["preview"] == "count\n3\n", count


async def test_db_query_refuses_a_missing_db_a_bad_cap_and_a_failing_statement(pg):  # noqa: F811
	await ready(pg)
	assert (await query(pg, "SELECT 1", suffix="nope"))["refusal"]["code"] == "not_found"
	assert (await query(pg, "SELECT 1", max_rows=0))["refusal"]["code"] == "bad_input"
	broken = await query(pg, "SELECT * FROM no_such_table")
	assert broken["refusal"]["code"] == "command_failed" and "42P01" in broken["summary"], broken
