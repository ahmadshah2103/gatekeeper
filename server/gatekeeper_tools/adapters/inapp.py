"""Run a listing script inside the app's own Python, through its `.venv` or `uv run`, and read its JSON answer."""

import json
import subprocess
from pathlib import Path

from gatekeeper_tools.adapters.base import AppCheckout
from gatekeeper_tools.model import RefusalCode, Refused


def python_for(app_dir: Path) -> list[str]:
	venv = app_dir / ".venv" / "bin" / "python"
	return [str(venv)] if venv.exists() else ["uv", "run", "--quiet", "--directory", str(app_dir), "python"]


def run_json(app: AppCheckout, script: Path, arg: str, what: str):
	"""Feed the script on stdin with `arg` as argv[1]. A failure refuses with the last lines of its stderr."""
	proc = subprocess.run(
		[*([str(app.python)] if app.python else python_for(app.dir)), "-", arg],
		input=script.read_text(),
		cwd=app.dir,
		env=app.env,
		capture_output=True,
		text=True,
		timeout=300,
		check=False,
	)
	if proc.returncode != 0:
		tail = "\n".join(proc.stderr.strip().splitlines()[-5:])
		raise Refused(RefusalCode.adapter_failed, f"{what} failed for {arg} in {app.dir}: {tail}")
	return json.loads(proc.stdout)
