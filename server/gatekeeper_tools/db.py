"""A run's databases. Every name is a DbName, so no operation here can reach a database outside the run's prefix.

Admin SQL runs as the container's superuser through `docker exec`. Helpers get a per-run role that may only read.
"""

import csv
import hashlib
import io
import re
import subprocess
import time
from pathlib import Path

from gatekeeper_tools import procenv, secrets, services
from gatekeeper_tools.config import RepoProfile, Workspace
from gatekeeper_tools.model import Artifact, DbName, RefusalCode, Refused, Run

SQL_ERROR = re.compile(r"ERROR:\s+([0-9A-Z]{5}):\s*(.*)")
TAIL = 1200
SYSTEM_SCHEMAS = "nspname NOT LIKE 'pg\\_%' AND nspname <> 'information_schema'"
# insufficient_privilege from the role, read_only_sql_transaction from the transaction: either means a write was refused.
WRITE_REFUSED = {"42501", "25006"}
QUERY_CANCELED = "57014"
CURSORABLE = re.compile(r"^\(*\s*(select|with|values|table)\b", re.IGNORECASE)


class PgError(Exception):
	def __init__(self, state: str, message: str):
		super().__init__(f"{state}: {message}")
		self.state = state
		self.message = message


class Pg:
	"""One Postgres container of a run."""

	def __init__(self, run: Run, handle: services.Handle):
		self.run = run
		self.handle = handle
		self.ro = f"{run.db_prefix}ro"

	def psql(self, db: str, text: str, read_only: bool, output: list[str]) -> str:
		"""psql's output for text, as the admin or the read-only role. Raises PgError with the SQLSTATE on the first error."""
		user = ["-h", "127.0.0.1", "-U", self.ro] if read_only else ["-U", services.PG_ADMIN]
		secret = ["-e", f"PGPASSWORD={services.secret(self.run, 'ro')}"] if read_only else []
		cmd = ["exec", "-i", *secret, self.handle.container, "psql", *user, "-d", db, "-X", "-q", *output, "-v", "ON_ERROR_STOP=1"]
		out = services.docker(*cmd, stdin=("\\set VERBOSITY verbose\n" + text).encode(), check=False)
		if out.returncode != 0:
			err = out.stderr.decode(errors="replace")
			match = SQL_ERROR.search(err)
			raise PgError(match.group(1) if match else "?????", match.group(2) if match else err.strip()[-TAIL:])
		return out.stdout.decode(errors="replace")

	def sql(self, db: str, text: str, read_only: bool = False) -> list[list[str]]:
		"""Rows as lists of strings. Raises PgError with the SQLSTATE on the first error."""
		return [line.split("\t") for line in self.psql(db, text, read_only, ["-A", "-t", "-F", "\t"]).splitlines() if line]

	def admin(self, db: str, text: str) -> list[list[str]]:
		try:
			return self.sql(db, text)
		except PgError as exc:
			raise Refused(RefusalCode.command_failed, f"SQL on {db} failed: {exc}") from exc

	def exists(self, db: DbName) -> bool:
		return bool(self.admin("postgres", f"SELECT 1 FROM pg_database WHERE datname = '{db}'"))

	def holders(self, db: DbName) -> list[str]:
		rows = self.admin("postgres", f"SELECT pid, usename, application_name, client_addr FROM pg_stat_activity WHERE datname = '{db}' AND pid <> pg_backend_pid()")
		return [f"pid {pid} user {user} app {app or '-'} from {addr or 'socket'}" for pid, user, app, addr in rows]

	def ensure_ro(self) -> None:
		password = services.secret(self.run, "ro")
		self.admin("postgres", f"""DO $$ BEGIN
			IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{self.ro}') THEN
				CREATE ROLE {self.ro} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE BYPASSRLS PASSWORD '{password}';
			END IF; END $$;""")

	def grant_ro(self, db: DbName) -> None:
		"""Read access to every table that exists now. Called after each step that can add tables."""
		self.ensure_ro()
		self.admin("postgres", f"GRANT CONNECT ON DATABASE {db} TO {self.ro}")
		self.admin(db, f"""DO $$ DECLARE s text; BEGIN
			FOR s IN SELECT nspname FROM pg_namespace WHERE {SYSTEM_SCHEMAS} LOOP
				EXECUTE format('GRANT USAGE ON SCHEMA %I TO {self.ro}', s);
				EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA %I TO {self.ro}', s);
				EXECUTE format('GRANT SELECT ON ALL SEQUENCES IN SCHEMA %I TO {self.ro}', s);
			END LOOP; END $$;""")

	def counts(self, db: DbName) -> dict[str, int]:
		"""Exact row counts of every user table, extension tables left out."""
		rows = self.admin(db, f"""SELECT n.nspname || '.' || c.relname,
			(xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I.%I', n.nspname, c.relname), false, true, '')))[1]::text
			FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
			WHERE c.relkind IN ('r', 'p') AND {SYSTEM_SCHEMAS}
			AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'e')
			ORDER BY 1""")
		return {name: int(n) for name, n in rows}

	def _refuse_if_held(self, db: DbName, force: bool) -> None:
		held = self.holders(db)
		if not held:
			return
		if not force:
			raise Refused(RefusalCode.busy, f"{db} has open connections: {'; '.join(held)}. Close them, or pass force on this run-owned DB.")
		self.admin("postgres", f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '{db}' AND pid <> pg_backend_pid()")


def build(pg: Pg, db: DbName, extensions: list[str]) -> bool:
	created = not pg.exists(db)
	if created:
		pg.admin("postgres", f"CREATE DATABASE {db}")
	for ext in extensions:
		pg.admin(db, f'CREATE EXTENSION IF NOT EXISTS "{ext}"')
	pg.grant_ro(db)
	return created


def drop(pg: Pg, db: DbName) -> bool:
	existed = pg.exists(db)
	pg.admin("postgres", f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
	return existed


def clone(pg: Pg, source: DbName, target: DbName, force: bool) -> None:
	"""A fresh copy of source. Postgres copies a template only while nobody is connected to it."""
	if not pg.exists(source):
		raise Refused(RefusalCode.not_found, f"no database {source}")
	pg._refuse_if_held(source, force)
	if pg.exists(target):
		pg._refuse_if_held(target, force)
		pg.admin("postgres", f"DROP DATABASE {target}")
	pg.admin("postgres", f"CREATE DATABASE {target} TEMPLATE {source}")
	pg.grant_ro(target)


def dump(pg: Pg, db: DbName) -> Artifact:
	if not pg.exists(db):
		raise Refused(RefusalCode.not_found, f"no database {db}")
	out = services.docker("exec", pg.handle.container, "pg_dump", "-Fc", "-U", services.PG_ADMIN, "-d", db)
	path = pg.run.folder / "dumps" / f"{db}.dump"
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_bytes(out.stdout)
	return Artifact(path=str(path), sha256=hashlib.sha256(out.stdout).hexdigest(), bytes=len(out.stdout), preview="")


def restore(pg: Pg, db: DbName, source: Path, force: bool) -> dict[str, int]:
	if not source.is_file():
		raise Refused(RefusalCode.not_found, f"no dump at {source}")
	if pg.exists(db):
		pg._refuse_if_held(db, force)
		pg.admin("postgres", f"DROP DATABASE {db}")
	pg.admin("postgres", f"CREATE DATABASE {db}")
	out = services.docker("exec", "-i", pg.handle.container, "pg_restore", "--no-owner", "--no-privileges", "-U", services.PG_ADMIN, "-d", db,
		stdin=source.read_bytes(), check=False)
	if out.returncode != 0:
		raise Refused(RefusalCode.command_failed, f"pg_restore into {db} failed: {out.stderr.decode(errors='replace')[-TAIL:]}")
	pg.grant_ro(db)
	counts = pg.counts(db)
	if not counts:
		raise Refused(RefusalCode.command_failed, f"restore into {db} finished with no tables")
	return counts


def query(pg: Pg, db: DbName, statement: str, max_rows: int, seconds: int) -> tuple[str, int, bool]:
	"""One statement as the read-only role, inside a read-only transaction that is rolled back.

	Returns the rows as CSV with a header, how many rows it holds, and whether rows past max_rows were cut. A query is read
	through a cursor, so no more than max_rows + 1 rows leave the server. Any other statement, such as EXPLAIN, runs as it is.
	"""
	body = statement.strip().rstrip(";").strip()
	if not body:
		raise Refused(RefusalCode.bad_input, "sql is empty")
	step = f"DECLARE gk_query NO SCROLL CURSOR FOR {body}\n;\nFETCH FORWARD {max_rows + 1} FROM gk_query;" if CURSORABLE.match(body) else f"{body}\n;"
	try:
		out = pg.psql(db, f"SET statement_timeout = '{seconds}s';\nBEGIN TRANSACTION READ ONLY;\n{step}\nROLLBACK;\n", True, ["--csv"])
	except PgError as exc:
		if exc.state in WRITE_REFUSED:
			raise Refused(RefusalCode.read_only, f"{pg.ro} may only read {db}; refused with {exc.state}: {exc.message}") from exc
		if exc.state == QUERY_CANCELED:
			raise Refused(RefusalCode.command_failed, f"the query ran past {seconds} s and was canceled") from exc
		raise Refused(RefusalCode.command_failed, f"SQL on {db} failed with {exc.state}: {exc.message}") from exc
	header, *rows = list(csv.reader(io.StringIO(out))) or [[]]
	text = io.StringIO()
	if header:
		csv.writer(text, lineterminator="\n").writerows([header, *rows[:max_rows]])
	return text.getvalue(), min(len(rows), max_rows), len(rows) > max_rows


def connection(pg: Pg, db: DbName) -> tuple[dict[str, str], dict[str, str]]:
	"""The substitutions and libpq env that point a command at one run database."""
	password = services.secret(pg.run, services.PG_ADMIN)
	ctx = {"RUN_DB": db, "DB_URL": f"postgresql://{services.PG_ADMIN}:{password}@127.0.0.1:{pg.handle.port}/{db}"}
	env = {"PGHOST": "127.0.0.1", "PGPORT": str(pg.handle.port), "PGUSER": services.PG_ADMIN, "PGPASSWORD": password, "PGDATABASE": db}
	return ctx, env


def command_env(pg: Pg, ws: Workspace, profile: RepoProfile, app: str, checkout: Path, db: DbName) -> tuple[dict[str, str], dict[str, str]]:
	"""The substitution context and env for a command that works on one run database.

	The actors' password goes in env only, as GATEKEEPER_ACTOR_PASSWORD, never in a substitution that could reach a command line.
	"""
	db_ctx, db_env = connection(pg, db)
	ctx = procenv.static_ctx(profile, checkout, app) | {"RUN_SECRET": services.secret(pg.run, "run_secret")} | db_ctx
	env = procenv.build(ws, profile, app, ctx, strict=False) | db_env
	cfg = profile.config.apps[app]
	if cfg.auth and cfg.auth.kind != "none":
		env["GATEKEEPER_ACTOR_PASSWORD"] = secrets.actor_password(pg.run, ws, cfg)
	return ctx, env


def migrate(pg: Pg, ws: Workspace, profile: RepoProfile, app: str, checkout: Path, db: DbName) -> float:
	"""Run the app's migrate command on one run database. Returns its seconds."""
	ctx, env = command_env(pg, ws, profile, app, checkout, db)
	command = procenv.substitute(profile.config.apps[app].db.migrate, ctx)
	took = run_command(command, checkout, env, pg.run.folder / "logs" / f"migrate-{db}.log", "migrate", secrets.known(pg.run, ws))
	pg.grant_ro(db)
	return took


def seed(pg: Pg, ws: Workspace, profile: RepoProfile, app: str, checkout: Path, db: DbName) -> float:
	"""Run the app's seed strategy on one run database. Returns its seconds."""
	strategy = profile.config.apps[app].db.seed
	ctx, env = command_env(pg, ws, profile, app, checkout, db)
	if strategy.strategy == "command":
		command = procenv.substitute(strategy.command, ctx)
	elif strategy.strategy == "sql":
		path = Path(procenv.substitute(strategy.path, ctx))
		command = f'psql -X -q -1 -v ON_ERROR_STOP=1 -f "{path if path.is_absolute() else checkout / path}"'
	else:
		return 0.0
	took = run_command(command, checkout, env, pg.run.folder / "logs" / f"seed-{db}.log", "seed", secrets.known(pg.run, ws))
	pg.grant_ro(db)
	return took


def run_command(command: str, cwd: Path, env: dict[str, str], log: Path, what: str, hide: list[str]) -> float:
	"""Run a workspace command through sh. The full output goes to the log, which the secrets filter rewrites once the command ends."""
	log.parent.mkdir(parents=True, exist_ok=True)
	start = time.monotonic()
	with log.open("wb") as out:
		code = subprocess.run(["sh", "-c", command], cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT, check=False).returncode
	took = time.monotonic() - start
	secrets.redact_file(log, hide)
	if code != 0:
		tail = log.read_text(errors="replace")[-TAIL:]
		raise Refused(RefusalCode.command_failed, f"{what} exited {code} after {took:.0f} s. Log {log}. Tail: {tail}")
	return took
