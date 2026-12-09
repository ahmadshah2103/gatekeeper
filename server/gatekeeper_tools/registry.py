"""The machine-wide run registry: one SQLite file shared by every session on this machine."""

import json
import socket
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from gatekeeper_tools import settings
from gatekeeper_tools.model import (
	ACTIVE,
	PORT_BASE,
	PORT_BLOCKS,
	PORTS_PER_RUN,
	TRANSITIONS,
	ProcRow,
	PrState,
	RefusalCode,
	Refused,
	Run,
	RunState,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
	id TEXT PRIMARY KEY,
	base_key TEXT NOT NULL,
	workspace TEXT NOT NULL,
	state TEXT NOT NULL,
	port_block INTEGER NOT NULL,
	folder TEXT NOT NULL,
	created_at TEXT NOT NULL,
	prs TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS checkpoints (
	run TEXT NOT NULL REFERENCES runs(id),
	n INTEGER NOT NULL,
	at TEXT NOT NULL,
	prs TEXT NOT NULL,
	delta TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS procs (
	run TEXT NOT NULL REFERENCES runs(id),
	kind TEXT NOT NULL,
	pgid INTEGER NOT NULL,
	lstart TEXT NOT NULL,
	port INTEGER,
	log TEXT NOT NULL,
	PRIMARY KEY (run, kind)
);
"""
IMPORTED = -1  # the port block of a run made elsewhere, see adopt()


def port_free(port: int) -> bool:
	"""Free to listen on. SO_REUSEADDR, as servers set it, so a port left in TIME_WAIT by a closed client still counts as free."""
	with socket.socket() as sock:
		sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
		try:
			sock.bind(("127.0.0.1", port))
		except OSError:
			return False
	return True


def _block_free(block: int) -> bool:
	"""No listener on any port of the block, so another gatekeeper home or another program cannot collide with the run."""
	start = PORT_BASE + block * PORTS_PER_RUN
	return all(port_free(port) for port in range(start, start + PORTS_PER_RUN))


@contextmanager
def connect(write: bool = False):
	"""One connection per call. A write call holds the database lock from its first statement."""
	settings.home().mkdir(parents=True, exist_ok=True)
	conn = sqlite3.connect(settings.home() / "registry.sqlite", timeout=30, isolation_level=None)
	conn.row_factory = sqlite3.Row
	try:
		conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
		for statement in SCHEMA.split(";"):
			if statement.strip():
				conn.execute(statement)
		yield conn
		conn.execute("COMMIT")
	except BaseException:
		if conn.in_transaction:
			conn.execute("ROLLBACK")
		raise
	finally:
		conn.close()


def _row_to_run(row: sqlite3.Row) -> Run:
	return Run(
		id=row["id"],
		workspace=row["workspace"],
		prs=[PrState(**p) for p in json.loads(row["prs"])],
		state=RunState(row["state"]),
		port_block=row["port_block"],
		folder=Path(row["folder"]),
		created_at=datetime.fromisoformat(row["created_at"]),
	)


def _live(conn: sqlite3.Connection) -> list[Run]:
	"""Active runs whose folder still exists. A run whose folder is gone is stale and holds nothing, and so does an imported one."""
	rows = conn.execute(f"SELECT * FROM runs WHERE state IN ({','.join('?' * len(ACTIVE))})", list(ACTIVE)).fetchall()
	return [run for run in map(_row_to_run, rows) if run.folder.is_dir() and run.port_block != IMPORTED]


def create(workspace: str, base_key: str, prs: list[PrState]) -> Run:
	with connect(write=True) as conn:
		live = _live(conn)
		if len(live) >= settings.max_active_runs():
			held = ", ".join(r.id for r in live)
			raise Refused(RefusalCode.busy, f"{len(live)} active run(s) already: {held}. Tear one down or raise max runs.")
		taken = {r.port_block for r in live}
		block = next((b for b in range(PORT_BLOCKS) if b not in taken and _block_free(b)), None)
		if block is None:
			raise Refused(RefusalCode.no_ports, "every port block is held by a live run")
		n = conn.execute("SELECT COUNT(*) FROM runs WHERE base_key = ?", (base_key,)).fetchone()[0] + 1
		run_id = f"{base_key}-r{n}"
		folder = settings.runs_root() / run_id
		folder.mkdir(parents=True, exist_ok=True)
		now = datetime.now(UTC)
		conn.execute(
			"INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
			(run_id, base_key, workspace, RunState.created, block, str(folder), now.isoformat(), json.dumps([p.model_dump() for p in prs])),
		)
		conn.execute(
			"INSERT INTO checkpoints VALUES (?, 1, ?, ?, ?)",
			(run_id, now.isoformat(), json.dumps([p.model_dump() for p in prs]), json.dumps({})),
		)
	return get(run_id)


def adopt(run: Run) -> Run:
	"""Register a run that was made on another machine, such as a CI run's artifact. It keeps its state and PR heads, and
	holds no ports, processes or containers, so it takes no run slot."""
	prs = json.dumps([p.model_dump() for p in run.prs])
	with connect(write=True) as conn:
		conn.execute(
			"INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
			(run.id, run.id, run.workspace, run.state, IMPORTED, str(run.folder), run.created_at.isoformat(), prs),
		)
		conn.execute("INSERT INTO checkpoints VALUES (?, 1, ?, ?, ?)", (run.id, run.created_at.isoformat(), prs, json.dumps({})))
	return get(run.id)


def get(run_id: str) -> Run:
	with connect() as conn:
		row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
	if row is None:
		raise Refused(RefusalCode.not_found, f"no run {run_id}")
	return _row_to_run(row)


def all_runs() -> list[Run]:
	with connect() as conn:
		return [_row_to_run(r) for r in conn.execute("SELECT * FROM runs ORDER BY created_at").fetchall()]


def advance(run_id: str, to: RunState) -> Run:
	with connect(write=True) as conn:
		row = conn.execute("SELECT state FROM runs WHERE id = ?", (run_id,)).fetchone()
		if row is None:
			raise Refused(RefusalCode.not_found, f"no run {run_id}")
		current = RunState(row["state"])
		if to not in TRANSITIONS[current]:
			raise Refused(RefusalCode.bad_state, f"run {run_id} is {current}; it cannot move to {to}")
		conn.execute("UPDATE runs SET state = ? WHERE id = ?", (to, run_id))
	return get(run_id)


def require(run_id: str, *states: RunState) -> Run:
	run = get(run_id)
	if run.state not in states:
		raise Refused(RefusalCode.bad_state, f"run {run_id} is {run.state}; this tool needs {', '.join(states)}")
	return run


def seen_shas(run_id: str) -> dict[str, list[str]]:
	"""Each PR repo's head SHAs across the run's checkpoints, oldest first. The last one is the current head."""
	with connect() as conn:
		rows = conn.execute("SELECT prs FROM checkpoints WHERE run = ? ORDER BY n", (run_id,)).fetchall()
	seen: dict[str, list[str]] = {}
	for row in rows:
		for pr in json.loads(row["prs"]):
			heads = seen.setdefault(pr["repo"], [])
			if pr["head_sha"] in heads:
				heads.remove(pr["head_sha"])
			heads.append(pr["head_sha"])
	return seen


def checkpoint(run_id: str, prs: list[PrState], delta: dict) -> int:
	with connect(write=True) as conn:
		n = conn.execute("SELECT COALESCE(MAX(n), 0) + 1 FROM checkpoints WHERE run = ?", (run_id,)).fetchone()[0]
		conn.execute(
			"INSERT INTO checkpoints VALUES (?, ?, ?, ?, ?)",
			(run_id, n, datetime.now(UTC).isoformat(), json.dumps([p.model_dump() for p in prs]), json.dumps(delta)),
		)
	return n


def proc_add(row: ProcRow) -> None:
	with connect(write=True) as conn:
		conn.execute("INSERT OR REPLACE INTO procs VALUES (?, ?, ?, ?, ?, ?)", (row.run, row.kind, row.pgid, row.lstart, row.port, row.log))


def procs(run_id: str) -> list[ProcRow]:
	with connect() as conn:
		rows = conn.execute("SELECT * FROM procs WHERE run = ? ORDER BY kind", (run_id,)).fetchall()
	return [ProcRow(**dict(r)) for r in rows]


def proc_remove(run_id: str, kind: str) -> None:
	with connect(write=True) as conn:
		conn.execute("DELETE FROM procs WHERE run = ? AND kind = ?", (run_id, kind))
