"""The one place outside tools come from: a cache under the gatekeeper home, pinned by `tools.lock.json`.

Layout: `<cache>/<name>/<version>/` holds a tool, and `<cache>/<name>/<version>.json` records what was
installed: the lock entry it came from and the sha256 of every file. A download is checked against the lock before it
is unpacked, and the whole folder is checked against the record before every run, so a changed file refuses
`checksum_failed` instead of running. Only `install` downloads, and only a person runs it (`gatekeeper-tools install`).

`GATEKEEPER_<TOOL>` (for example GATEKEEPER_JAVA) points a tool at a file or folder the person already has. It is
pinned on first use in `<cache>/<name>/override.json` and checked the same way after that.
Node and the Chromium that Playwright installs are prerequisites from the system, found but not checksummed.
"""

import hashlib
import json
import os
import platform
import shutil
import subprocess
import tarfile
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from gatekeeper_tools import settings
from gatekeeper_tools.model import RefusalCode, Refused

SERVER_DIR = Path(__file__).resolve().parent.parent
SYSTEM = ("node", "chromium")
ARCH = {"aarch64": "arm64", "amd64": "x86_64"}
SKIPPED = {"__pycache__"}  # bytecode the interpreter writes beside a venv's sources
CHROMIUM = "console.log(require(process.argv[1]).chromium.executablePath())"


class Download(BaseModel):
	url: str
	sha256: str
	size: int
	entry: str | None = None  # where the tool sits in this platform's archive, when it differs


class Pin(BaseModel):
	kind: Literal["file", "archive", "venv", "npm"]
	version: str
	license: str
	entry: str
	platforms: dict[str, Download] = {}  # file and archive kinds: one per `<os>-<arch>`, or "any"
	package: str | None = None  # venv kind: the PyPI package
	dir: str | None = None  # npm kind: the folder, beside the lock, with package.json and package-lock.json
	probe: list[str] = []  # arguments that make a working tool exit 0


class Status(StrEnum):
	ok = "ok"
	missing = "missing"
	unsupported = "unsupported"
	checksum_failed = "checksum_failed"
	broken = "broken"


@dataclass(frozen=True)
class Check:
	tool: str
	version: str
	status: Status
	source: str  # cache, override or system
	path: Path | None
	detail: str


def lock_path() -> Path:
	return Path(os.environ.get("GATEKEEPER_TOOLS_LOCK", SERVER_DIR / "tools.lock.json"))


def lock() -> dict[str, Pin]:
	return {name: Pin.model_validate(pin) for name, pin in json.loads(lock_path().read_text())["tools"].items()}


def root() -> Path:
	return settings.tool_cache()


def platform_key() -> str:
	arch = platform.machine().lower()
	return f"{platform.system().lower()}-{ARCH.get(arch, arch)}"


def install_command(name: str) -> str:
	return f"uv run --frozen --project {SERVER_DIR} gatekeeper-tools install {name}"


def override_var(name: str) -> str:
	return f"GATEKEEPER_{name.upper()}"


def _download(pin: Pin) -> Download | None:
	return pin.platforms.get(platform_key()) or pin.platforms.get("any")


def _sources(pin: Pin) -> list[Path]:
	return [lock_path().parent / pin.dir / f for f in ("package.json", "package-lock.json")] if pin.kind == "npm" else []


def pin_hash(pin: Pin) -> str:
	"""Changes whenever the lock entry, or for npm the package files it points at, change."""
	h = hashlib.sha256(pin.model_dump_json().encode())
	for source in _sources(pin):
		h.update(source.read_bytes())
	return h.hexdigest()


def _sha256(path: Path) -> str:
	h = hashlib.sha256()
	with path.open("rb") as f:
		while chunk := f.read(1 << 20):
			h.update(chunk)
	return h.hexdigest()


def digest(path: Path) -> dict[str, str]:
	"""sha256 per file under path (or of path itself), with symlinks recorded by target. Bytecode caches are skipped."""
	if not path.is_dir():
		return {path.name: _sha256(path.resolve())}
	found = {}
	for folder, dirs, files in os.walk(path):
		dirs[:] = sorted(d for d in dirs if d not in SKIPPED and not (Path(folder) / d).is_symlink())
		links = [d for d in os.listdir(folder) if (Path(folder) / d).is_symlink()]
		for name in sorted({*files, *links}):
			p = Path(folder) / name
			found[str(p.relative_to(path))] = f"link:{os.readlink(p)}" if p.is_symlink() else _sha256(p)
	return found


def _differs(recorded: dict[str, str], now: dict[str, str]) -> list[str]:
	changed = [f"changed {f}" for f in recorded if f in now and now[f] != recorded[f]]
	return changed + [f"missing {f}" for f in recorded if f not in now] + [f"added {f}" for f in now if f not in recorded]


def _read(path: Path) -> dict | None:
	try:
		return json.loads(path.read_text())
	except (OSError, ValueError):
		return None


def _record(name: str, pin: Pin) -> Path:
	return root() / name / f"{pin.version}.json"


def _entry(pin: Pin) -> str:
	d = _download(pin)
	return d.entry if d and d.entry else pin.entry


def _system(name: str) -> Check:
	if name == "node":
		path = shutil.which("node")
		return Check(name, "", Status.ok if path else Status.missing, "system", Path(path) if path else None,
			"" if path else "install Node.js 20 or later and put `node` on PATH")
	node, modules = check("node"), check("playwright")
	path = chromium(node.path, modules.path) if node.status is Status.ok and modules.status is Status.ok else None
	return Check(name, "", Status.ok if path else Status.missing, "system", path,
		"" if path else f"Chromium comes with Playwright. Install both: {install_command('playwright')}")


def _check_override(name: str, pin: Pin, path: Path) -> tuple[Check, dict[str, str] | None]:
	"""The check, plus the digest to pin when this path has not been pinned yet."""
	var = override_var(name)
	if not path.exists():
		return Check(name, pin.version, Status.missing, "override", None, f"{var}={path} does not exist"), None
	now, record = digest(path), root() / name / "override.json"
	pinned = _read(record)
	if pinned and pinned["path"] == str(path):
		bad = _differs(pinned["files"], now)
		if bad:
			return Check(name, pin.version, Status.checksum_failed, "override", path,
				f"{var}={path} changed since it was pinned on {pinned['at']}: {', '.join(bad[:3])}. "
				f"If you changed it on purpose, delete {record} to pin it again."), None
		return Check(name, pin.version, Status.ok, "override", path, f"{var}, pinned {pinned['at']}"), None
	return Check(name, pin.version, Status.ok, "override", path, f"{var}, pinned on first use"), now


def check(name: str) -> Check:
	"""Where the tool is and whether it may run. Reads only."""
	if name in SYSTEM:
		return _system(name)
	return _check(name, lock()[name])[0]


def _check(name: str, pin: Pin) -> tuple[Check, dict[str, str] | None]:
	if raw := os.environ.get(override_var(name)):
		return _check_override(name, pin, Path(raw))
	if pin.kind in ("file", "archive") and _download(pin) is None:
		return Check(name, pin.version, Status.unsupported, "cache", None,
			f"{name} {pin.version} has no build for {platform_key()} (builds: {', '.join(sorted(pin.platforms))})"), None
	folder, record = root() / name / pin.version, _read(_record(name, pin))
	if record is None:
		return Check(name, pin.version, Status.missing, "cache", None, f"not installed. Install it: {install_command(name)}"), None
	if record["lock"] != pin_hash(pin):
		return Check(name, pin.version, Status.missing, "cache", None,
			f"installed from a different tools.lock.json entry. Install it again: {install_command(name)}"), None
	bad = _differs(record["files"], digest(folder))
	if bad:
		return Check(name, pin.version, Status.checksum_failed, "cache", folder,
			f"{folder} does not match what was installed: {', '.join(bad[:3])}. Install it again: {install_command(name)}"), None
	return Check(name, pin.version, Status.ok, "cache", folder / _entry(pin), ""), None


def require(name: str) -> Path:
	"""The checked path of a tool, or a refusal: tool_missing, unsupported or checksum_failed. Pins an override on first use."""
	if name in SYSTEM:
		c = _system(name)
	else:
		c, pin_now = _check(name, lock()[name])
		if pin_now is not None:
			record = root() / name / "override.json"
			record.parent.mkdir(parents=True, exist_ok=True)
			record.write_text(json.dumps({"path": str(c.path), "at": datetime.now(UTC).isoformat(timespec="seconds"), "files": pin_now}))
	if c.status is Status.ok and c.path:
		return c.path
	code = {Status.unsupported: RefusalCode.unsupported, Status.checksum_failed: RefusalCode.checksum_failed}.get(c.status, RefusalCode.tool_missing)
	raise Refused(code, f"{name}: {c.detail}")


def probe(c: Check) -> Check:
	"""Run a found tool's probe, so a tool that is present but cannot start here shows as broken."""
	args = lock()[c.tool].probe if c.tool not in SYSTEM else []
	if c.status is not Status.ok or not args or c.path is None:
		return c
	try:
		out = subprocess.run([str(c.path), *args], capture_output=True, text=True, timeout=60, check=False)
	except OSError as exc:
		return Check(c.tool, c.version, Status.broken, c.source, c.path, f"{c.path} does not start: {exc}")
	if out.returncode != 0:
		last = (out.stderr or out.stdout).strip().splitlines()[-1:] or ["no output"]
		return Check(c.tool, c.version, Status.broken, c.source, c.path, f"`{c.path.name} {' '.join(args)}` exited {out.returncode}: {last[0][:200]}")
	return c


def chromium(node: Path | None, modules: Path | None) -> Path | None:
	"""The Chromium the given Playwright install launches, when it is installed."""
	if not node or not modules:
		return None
	out = subprocess.run([str(node), "-e", CHROMIUM, str(modules / "playwright")], capture_output=True, text=True, timeout=60, check=False)
	path = Path(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip() else None
	return path if path and path.exists() else None


def drift() -> list[dict]:
	"""Cached tools that differ from tools.lock.json: a version the lock no longer names, a lock entry changed since the
	install, or files changed since the install. Reads only."""
	pins, found = lock(), []
	for record_path in sorted(root().glob("*/*.json")):
		name, version = record_path.parent.name, record_path.stem
		if version == "override":
			continue
		record, pin = _read(record_path) or {}, pins.get(name)
		if pin is None or pin.version != version:
			found.append({"tool": name, "version": version, "drift": "stale", "detail": f"the lock pins {pin.version if pin else 'no such tool'}"})
		elif record.get("lock") != pin_hash(pin):
			found.append({"tool": name, "version": version, "drift": "lock_changed", "detail": f"reinstall: {install_command(name)}"})
		elif bad := _differs(record.get("files", {}), digest(record_path.parent / version)):
			found.append({"tool": name, "version": version, "drift": "tampered", "detail": ", ".join(bad[:3])})
	return found


# Installing. Only `gatekeeper-tools install` calls this; no review tool downloads.


def _fetch(d: Download, into: Path) -> Path:
	into.mkdir(parents=True, exist_ok=True)
	tmp = into / f".download-{os.getpid()}"
	try:
		subprocess.run(["curl", "-fsSL", "--proto", "=https,file", "-o", str(tmp), d.url], check=True, capture_output=True, timeout=1800)
	except subprocess.CalledProcessError as exc:
		tmp.unlink(missing_ok=True)
		raise Refused(RefusalCode.command_failed, f"could not download {d.url}: {exc.stderr.decode(errors='replace').strip()[-300:]}") from exc
	got = _sha256(tmp)
	if got != d.sha256:
		tmp.unlink()
		raise Refused(RefusalCode.checksum_failed, f"{d.url} has sha256 {got}, but tools.lock.json pins {d.sha256}. Nothing was installed.")
	return tmp


def _run(argv: list[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
	out = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=1800, check=False)
	if out.returncode != 0:
		raise Refused(RefusalCode.command_failed, f"`{' '.join(argv[:3])}` exited {out.returncode}: {(out.stderr or out.stdout).strip()[-600:]}")


def _unpack(name: str, pin: Pin, folder: Path) -> None:
	d = _download(pin)
	if d is None:
		raise Refused(RefusalCode.unsupported, f"{name} {pin.version} has no build for {platform_key()}")
	tmp = _fetch(d, folder.parent)
	try:
		if pin.kind == "file":
			tmp.chmod(0o755)
			tmp.replace(folder / _entry(pin))
			return
		staging = folder.parent / f".unpack-{pin.version}"
		shutil.rmtree(staging, ignore_errors=True)
		with tarfile.open(tmp) as tar:
			tar.extractall(staging, filter="data")
		tops = list(staging.iterdir())
		top = tops[0] if len(tops) == 1 and tops[0].is_dir() else staging
		folder.rmdir()
		top.replace(folder)
		shutil.rmtree(staging, ignore_errors=True)
	finally:
		tmp.unlink(missing_ok=True)


def _venv(name: str, pin: Pin, folder: Path) -> None:
	_run(["uv", "venv", "--quiet", "--python", "3.12", str(folder / "venv")])
	_run(["uv", "pip", "install", "--quiet", "--python", str(folder / "venv" / "bin" / "python"), f"{pin.package}=={pin.version}"])


def _npm(name: str, pin: Pin, folder: Path) -> None:
	for source in _sources(pin):
		shutil.copy(source, folder / source.name)
	_run(["npm", "ci", "--prefix", str(folder), "--ignore-scripts", "--no-audit", "--no-fund"])
	_run([shutil.which("node") or "node", str(folder / "node_modules" / "playwright" / "cli.js"), "install", "chromium"])


INSTALLERS = {"file": _unpack, "archive": _unpack, "venv": _venv, "npm": _npm}


def install(name: str) -> Check:
	"""Fetch, check and unpack one tool into the cache, replacing what was there. The record is written last, so an
	install that stops half way leaves the tool missing, never trusted."""
	pin = lock()[name]
	folder, record = root() / name / pin.version, _record(name, pin)
	record.unlink(missing_ok=True)
	shutil.rmtree(folder, ignore_errors=True)
	folder.mkdir(parents=True)
	try:
		INSTALLERS[pin.kind](name, pin, folder)
	except BaseException:
		shutil.rmtree(folder, ignore_errors=True)
		raise
	record.write_text(json.dumps({"tool": name, "version": pin.version, "lock": pin_hash(pin), "at": datetime.now(UTC).isoformat(timespec="seconds"),
		"files": digest(folder)}, indent=1))
	return _check(name, pin)[0]
