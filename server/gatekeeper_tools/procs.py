"""Processes a run starts. Each runs in its own session, so its pid is its process group, and the registry row is the only
handle: stop and teardown signal that group, after checking the start time still matches, and never search by name or cwd.
"""

import os
import shlex
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from gatekeeper_tools import registry, secrets
from gatekeeper_tools.model import SERVICE_SLOTS, ProcRow, RefusalCode, Refused, Run

HEALTH_SECONDS = 240
TAIL = 1500

# Forks once so the server never holds the child: launchd reaps it, and the server keeps no zombies that look alive.
LAUNCH = """import os, sys
pid = os.fork()
if pid:
	print(pid, flush=True)
	os._exit(0)
os.setsid()
log = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
os.dup2(log, 1)
os.dup2(log, 2)
os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
os.execvp(sys.argv[2], sys.argv[2:])
"""


def lstart(pid: int) -> str | None:
	out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, check=False)
	return out.stdout.strip() or None


def alive(row: ProcRow) -> bool:
	try:
		os.killpg(row.pgid, 0)
	except (ProcessLookupError, PermissionError):
		return False
	return lstart(row.pgid) == row.lstart


def reap(run_id: str, hide: list[str]) -> list[str]:
	"""Drop rows whose process is gone or was replaced by another with the same pid, and filter their logs. Returns their kinds."""
	stale = [row for row in registry.procs(run_id) if not alive(row)]
	for row in stale:
		registry.proc_remove(run_id, row.kind)
		secrets.redact_file(Path(row.log), hide)
	return [row.kind for row in stale]


def live(run_id: str) -> dict[str, ProcRow]:
	return {row.kind: row for row in registry.procs(run_id) if alive(row)}


def free_port(run: Run, taken: set[int]) -> int:
	for port in run.ports[SERVICE_SLOTS:]:
		if port not in taken and registry.port_free(port):
			return port
	raise Refused(RefusalCode.no_ports, f"run {run.id} has used all {len(run.ports) - SERVICE_SLOTS} process ports. Stop a scratch server.")


def start(run: Run, kind: str, cmd: str, shell: bool, cwd: Path, env: dict[str, str], port: int | None) -> ProcRow:
	log = run.folder / "logs" / f"{kind}.log"
	log.parent.mkdir(parents=True, exist_ok=True)
	log.write_text(f"--- {datetime.now(UTC).isoformat()} {kind}\n")
	argv = ["sh", "-c", cmd] if shell else shlex.split(cmd)
	out = subprocess.run([sys.executable, "-c", LAUNCH, str(log), *argv], cwd=cwd, env=env, capture_output=True, text=True, check=False)
	if out.returncode != 0 or not out.stdout.strip().isdigit():
		raise Refused(RefusalCode.command_failed, f"could not start {kind}: {out.stderr.strip()[-TAIL:]}")
	pid = int(out.stdout.strip())
	row = ProcRow(run=run.id, kind=kind, pgid=pid, lstart=lstart(pid) or "", port=port, log=str(log))
	registry.proc_add(row)
	return row


def stop(row: ProcRow, hide: list[str], grace: float = 10) -> None:
	"""Stop the process group, drop its row, and pass its log through the secrets filter now that nothing writes to it."""
	if alive(row):
		os.killpg(row.pgid, signal.SIGTERM)
		deadline = time.monotonic() + grace
		while time.monotonic() < deadline and alive(row):
			time.sleep(0.2)
		if alive(row):
			os.killpg(row.pgid, signal.SIGKILL)
	registry.proc_remove(row.run, row.kind)
	secrets.redact_file(Path(row.log), hide)


def tail(row: ProcRow, hide: list[str]) -> str:
	return secrets.redact(Path(row.log).read_text(errors="replace"), hide)[-TAIL:]


def answers(row: ProcRow, health_path: str) -> bool:
	try:
		with urllib.request.urlopen(f"http://127.0.0.1:{row.port}{health_path}", timeout=5) as resp:
			return resp.status < 400
	except (urllib.error.URLError, OSError):
		return False


def wait_healthy(row: ProcRow, health_path: str | None, hide: list[str], seconds: float = HEALTH_SECONDS) -> float:
	"""Wait until the health path answers below 400, or for two seconds of life when there is no health path."""
	start = time.monotonic()
	deadline = start + (seconds if health_path else 2)
	while time.monotonic() < deadline:
		if not alive(row):
			registry.proc_remove(row.run, row.kind)
			secrets.redact_file(Path(row.log), hide)
			raise Refused(RefusalCode.command_failed, f"{row.kind} exited. Log {row.log}. Tail: {tail(row, hide)}")
		if health_path and answers(row, health_path):
			return time.monotonic() - start
		time.sleep(0.5)
	if health_path:
		stop(row, hide)
		raise Refused(RefusalCode.service_failed, f"{row.kind} did not answer {health_path} within {seconds:.0f} s. Log {row.log}. Tail: {tail(row, hide)}")
	return time.monotonic() - start
