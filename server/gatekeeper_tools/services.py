"""Containers a run needs, started from the images in the workspace config.

Docker labels are the record: every container carries the run id and the gatekeeper home, so ensure() finds its own
containers again after a crash and down() removes only them.
"""

import hashlib
import secrets
import shutil
import subprocess
import time

from pydantic import BaseModel

from gatekeeper_tools import settings
from gatekeeper_tools.config import App, Workspace
from gatekeeper_tools.model import SERVICE_SLOTS, RefusalCode, Refused, Run

PG_ADMIN = "postgres"
READY_SECONDS = 180


class Handle(BaseModel):
	name: str
	container: str
	image: str
	port: int


def home_label() -> str:
	return hashlib.sha256(str(settings.home().resolve()).encode()).hexdigest()[:12]


def docker(*args: str, stdin: bytes | None = None, check: bool = True) -> subprocess.CompletedProcess:
	if shutil.which("docker") is None:
		raise Refused(RefusalCode.unsupported, "docker is not installed. A local Postgres route is not built yet.")
	out = subprocess.run(["docker", *args], input=stdin, capture_output=True, check=False)
	if check and out.returncode != 0:
		raise Refused(RefusalCode.service_failed, f"docker {args[0]} failed: {out.stderr.decode(errors='replace')[-800:]}")
	return out


def secret(run: Run, name: str) -> str:
	"""A per-run password, made once and kept in the run folder with mode 600."""
	path = run.folder / "secrets" / name
	if not path.exists():
		path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
		path.write_text(secrets.token_hex(24))
		path.chmod(0o600)
	return path.read_text()


def _slot(ws: Workspace, repo: str, app: str, service: str) -> int:
	order = [
		(slug, app_name, svc.name)
		for slug in sorted(ws.repos)
		for app_name, app_cfg in sorted(ws.repos[slug].config.apps.items())
		for svc in app_cfg.services
	]
	index = order.index((repo, app, service))
	if index >= SERVICE_SLOTS:
		raise Refused(RefusalCode.no_ports, f"the workspace declares {len(order)} services; a run has {SERVICE_SLOTS} service ports")
	return index


def ensure(run: Run, ws: Workspace, repo: str, app_name: str) -> dict[str, Handle]:
	"""Start the app's services for the run, or find the ones already running. Waits until Postgres takes connections."""
	app: App = ws.repo(repo).config.apps[app_name]
	short = ws.repo(repo).config.name
	handles = {}
	for svc in app.services:
		port = run.ports[_slot(ws, repo, app_name, svc.name)]
		container = f"gk-{run.key8}-{short}-{app_name}-{svc.name}"
		handles[svc.name] = Handle(name=svc.name, container=container, image=svc.image, port=port)
		state = docker("inspect", "-f", '{{.State.Running}} {{index .Config.Labels "gatekeeper.run"}} {{index .Config.Labels "gatekeeper.home"}}', container, check=False)
		if state.returncode == 0:
			running, owner, home = state.stdout.decode().split()
			if (owner, home) != (run.id, home_label()):
				raise Refused(RefusalCode.busy, f"container {container} belongs to run {owner} of another gatekeeper home")
			if running != "true":
				docker("start", container)
			continue
		env = dict(svc.env)
		if app.db and svc.name == app.db.service:
			env |= {"POSTGRES_PASSWORD": secret(run, PG_ADMIN), "POSTGRES_USER": PG_ADMIN}
		started = docker(
			"run", "-d", "--name", container,
			"--label", f"gatekeeper.run={run.id}", "--label", f"gatekeeper.home={home_label()}",
			"-p", f"127.0.0.1:{port}:{_container_port(svc.image)}",
			*[a for k, v in env.items() for a in ("-e", f"{k}={v}")],
			svc.image,
			check=False,
		)
		if started.returncode != 0:
			docker("rm", "-f", container, check=False)
			raise Refused(RefusalCode.service_failed, f"could not start {svc.image} on port {port}: {started.stderr.decode(errors='replace')[-600:]}")
	if app.db:
		_wait_for_postgres(handles[app.db.service])
	return handles


def _container_port(image: str) -> int:
	known = {"postgres": 5432, "postgis": 5432, "redis": 6379, "valkey": 6379, "mysql": 3306, "mongo": 27017}
	repo = image.split("@")[0].split(":")[0].rsplit("/", 1)[-1]
	if repo not in known:
		raise Refused(RefusalCode.unsupported, f"no known port for image {image}")
	return known[repo]


def _wait_for_postgres(handle: Handle) -> None:
	"""The image's first start runs a socket-only init server, so only a TCP query proves it is ready."""
	deadline = time.monotonic() + READY_SECONDS
	while time.monotonic() < deadline:
		probe = docker("exec", handle.container, "psql", "-h", "127.0.0.1", "-U", PG_ADMIN, "-X", "-q", "-c", "select 1", check=False)
		if probe.returncode == 0:
			return
		time.sleep(1)
	raise Refused(RefusalCode.service_failed, f"{handle.container} did not take connections within {READY_SECONDS} s")


def containers(run_id: str | None = None) -> list[str]:
	"""Names of this home's containers, for one run or all. None without docker."""
	if shutil.which("docker") is None:
		return []
	filters = ["--filter", f"label=gatekeeper.home={home_label()}"]
	if run_id:
		filters += ["--filter", f"label=gatekeeper.run={run_id}"]
	return docker("ps", "-a", "--format", "{{.Names}}", *filters).stdout.decode().split()


def down(run_id: str | None = None) -> list[str]:
	"""Remove this home's containers, for one run or for all. Returns the names removed."""
	names = containers(run_id)
	if names:
		docker("rm", "-f", "-v", *names)
	return names

