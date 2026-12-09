"""Running the outside tools that `toolcache.require` found, and the plugin's own assets they load."""

import os
import signal
import subprocess
from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / "assets"
NODE_DIR = ASSETS / "node"


def run(argv: list[str], cwd: Path, env: dict[str, str], timeout: float) -> tuple[int | None, str]:
	"""Run a tool in its own process group, killing the whole group at the timeout. Returns its exit (None on timeout) and output."""
	proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
	try:
		out, _ = proc.communicate(timeout=timeout)
		return proc.returncode, out.decode(errors="replace")
	except subprocess.TimeoutExpired:
		os.killpg(proc.pid, signal.SIGKILL)
		out, _ = proc.communicate()
		return None, out.decode(errors="replace")


def out_dir(parent: Path) -> Path:
	"""A fresh numbered folder under parent, so a later call never overwrites the files an earlier finding cites as proof."""
	parent.mkdir(parents=True, exist_ok=True)
	n = sum(1 for _ in parent.iterdir()) + 1
	while True:
		try:
			(parent / str(n)).mkdir()
			return parent / str(n)
		except FileExistsError:
			n += 1
