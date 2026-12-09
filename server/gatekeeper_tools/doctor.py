"""What works on this machine: each outside tool's status on this OS, Docker, the disk against its caps, and tool drift."""

import shutil
import subprocess

from gatekeeper_tools import disk, toolcache
from gatekeeper_tools.toolcache import Status


def docker() -> dict:
	if shutil.which("docker") is None:
		return {"status": "missing", "detail": "docker is not on PATH. Without it, Postgres and Redis must come from a local server."}
	try:
		out = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True, timeout=30, check=False)
	except subprocess.TimeoutExpired:
		return {"status": "not_running", "detail": "`docker info` did not answer in 30 s"}
	if out.returncode != 0:
		return {"status": "not_running", "detail": (out.stderr.strip().splitlines() or ["docker info failed"])[-1][:200]}
	return {"status": "ok", "version": out.stdout.strip()}


def tools() -> list[dict]:
	checks = [toolcache.probe(toolcache.check(name)) for name in [*toolcache.lock(), *toolcache.SYSTEM]]
	return [{"tool": c.tool, "version": c.version, "status": c.status, "source": c.source, "path": str(c.path) if c.path else None,
		"detail": c.detail, **({"install": toolcache.install_command(c.tool)} if c.status is Status.missing and c.source == "cache" else {})}
		for c in checks]


def doctor() -> dict:
	return {"platform": toolcache.platform_key(), "tools": tools(), "docker": docker(), "disk": disk.report(), "drift": toolcache.drift()}


def summary(report: dict) -> str:
	counts = {}
	for t in report["tools"]:
		counts[t["status"]] = counts.get(t["status"], 0) + 1
	d = report["disk"]
	tools = ", ".join(f"{n} {s}" for s, n in sorted(counts.items()))
	free = f"{d['free_bytes'] / disk.GB:.1f} GB free{' (low)' if d['low'] else ''}"
	cap = f"{len(d['over_cap'])} run(s) over the {d['run_cap_bytes'] / disk.GB:g} GB cap"
	return f"doctor {report['platform']}: {tools}; docker {report['docker']['status']}; disk {free}, {cap}; {len(report['drift'])} drift"
