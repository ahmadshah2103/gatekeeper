"""Health checks for a run. Each returns a line that passes or fails; helpers start only when every line passes."""

from pathlib import Path

from pydantic import BaseModel

from gatekeeper_tools import procenv, procs
from gatekeeper_tools.config import Db
from gatekeeper_tools.db import Pg, PgError
from gatekeeper_tools.model import DbName, ProcRow

DENIED = "42501"


class Check(BaseModel):
	name: str
	ok: bool
	detail: str


def database(pg: Pg, db: DbName, cfg: Db, ctx: dict[str, str], label: str) -> list[Check]:
	if not pg.exists(db):
		return [Check(name=f"{label}db-up", ok=False, detail=f"{db} does not exist. Run db_build, db_migrate and seed.")]
	counts = pg.counts(db)
	checks = [Check(name=f"{label}db-up", ok=True, detail=f"{db} has {len(counts)} tables, {sum(counts.values())} rows")]
	checks.append(_read_only(pg, db, counts, label))
	checks += [_probe(pg, db, probe.name, probe.sql_file, probe.expect, ctx, label) for probe in cfg.probes]
	return checks


def _read_only(pg: Pg, db: DbName, counts: dict[str, int], label: str) -> Check:
	"""Proves the helper role reads everything and writes nothing: no table grants a write, and a live write is denied."""
	name = f"{label}db-read-only"
	if not counts or not any(counts.values()):
		return Check(name=name, ok=False, detail="no seeded rows to prove against. Run seed.")
	writable = pg.admin(db, f"""SELECT n.nspname || '.' || c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
		WHERE c.relkind IN ('r', 'p') AND n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema'
		AND has_table_privilege('{pg.ro}', c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')""")
	if writable:
		return Check(name=name, ok=False, detail=f"{pg.ro} may write to {', '.join(r[0] for r in writable[:5])}")
	table = max(counts, key=counts.__getitem__)
	schema, rel = table.split(".", 1)
	quoted = f'"{schema}"."{rel}"'
	column = pg.admin(db, f"""SELECT quote_ident(attname) FROM pg_attribute WHERE attrelid = '{quoted}'::regclass
		AND attnum > 0 AND NOT attisdropped AND attgenerated = '' AND attidentity = '' ORDER BY attnum LIMIT 1""")
	attempts = {"INSERT": f"INSERT INTO {quoted} SELECT * FROM {quoted} WHERE false"}
	if column:
		attempts["UPDATE"] = f"UPDATE {quoted} SET {column[0][0]} = {column[0][0]} WHERE false"
	for verb, sql in attempts.items():
		try:
			pg.sql(db, f"BEGIN; {sql}; ROLLBACK;", read_only=True)
			return Check(name=name, ok=False, detail=f"{pg.ro} ran {verb} on {table}")
		except PgError as exc:
			if exc.state != DENIED:
				return Check(name=name, ok=False, detail=f"{verb} on {table} failed with {exc}, not a permission denial")
	seen = int(pg.sql(db, f"SELECT count(*) FROM {quoted}", read_only=True)[0][0])
	if seen != counts[table]:
		return Check(name=name, ok=False, detail=f"{pg.ro} sees {seen} of {counts[table]} rows in {table}. Row security hides rows from it.")
	return Check(name=name, ok=True, detail=f"{pg.ro} sees all {seen} rows of {table}; {' and '.join(attempts)} denied")


def _probe(pg: Pg, db: DbName, name: str, sql_file: str, expect: str, ctx: dict[str, str], label: str) -> Check:
	path = Path(procenv.substitute(sql_file, ctx))
	path = path if path.is_absolute() else Path(ctx["REPO_DIR"]) / path
	if not path.is_file():
		return Check(name=f"{label}probe-{name}", ok=False, detail=f"no probe file {path}")
	try:
		rows = pg.sql(db, path.read_text(), read_only=True)
	except PgError as exc:
		return Check(name=f"{label}probe-{name}", ok=False, detail=f"probe failed: {exc}")
	got = "\n".join("\t".join(r) for r in rows).strip()
	return Check(name=f"{label}probe-{name}", ok=got == expect, detail=f"expected {expect!r}, got {got!r}")


def built(marker: Path, head: str, label: str) -> Check:
	"""A library app's line: its build steps finished at the run's head. build_up writes the marker only after they pass."""
	at = marker.read_text() if marker.is_file() else None
	if at != head:
		return Check(name=f"{label}built", ok=False, detail=f"no build at the head {head[:12]}" + (f", last built at {at[:12]}" if at else "") + ". Call build_up.")
	return Check(name=f"{label}built", ok=True, detail=f"install and build passed at {head[:12]}")


def processes(rows: list[ProcRow], health_paths: dict[str, str | None]) -> list[Check]:
	"""One line per recorded process: still the process that was started, and its health path answers."""
	checks = []
	for row in rows:
		name = f"proc-{row.kind}"
		if not procs.alive(row):
			checks.append(Check(name=name, ok=False, detail=f"exited. Log {row.log}"))
			continue
		path = health_paths.get(row.kind.split(".", 1)[1] if not row.kind.startswith("scratch.") else row.kind.split(".", 2)[2])
		if path and not procs.answers(row, path):
			checks.append(Check(name=name, ok=False, detail=f"alive but {path} on port {row.port} does not answer"))
		else:
			checks.append(Check(name=name, ok=True, detail=f"port {row.port}" + (f", {path} answers" if path else "")))
	return checks
