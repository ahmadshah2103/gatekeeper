"""Secrets a run holds, and the filter every written file passes through.

Secrets live as files: the run's own under `<run>/secrets/` (a 700 folder of 600 files), and the person's dev password at the
path the machine file names. Nothing else keeps a value. `redact` hides every known value and anything shaped like one.
"""

import os
import re
from pathlib import Path

from pydantic import BaseModel

from gatekeeper_tools import services
from gatekeeper_tools.config import SECRET_VALUE, App, Workspace
from gatekeeper_tools.model import RefusalCode, Refused, Run

HIDDEN = "[hidden]"
MIN_LEN = 4  # a shorter value would blank ordinary words out of every log
SESSION_PREFIX = "session-"
HEADER = re.compile(r"(?i)\b(set-cookie|cookie|authorization)([\"']?\s*:\s*[\"']?)([^\"'\r\n]+)")
BEARER = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}")
JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*")


class Session(BaseModel):
	"""A logged-in actor: the header that carries it, and every part of it that must never be written elsewhere."""

	header: str
	value: str
	parts: list[str]


def folder(run: Run) -> Path:
	path = run.folder / "secrets"
	path.mkdir(mode=0o700, parents=True, exist_ok=True)
	return path


def write_private(path: Path, text: str) -> None:
	fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
	with os.fdopen(fd, "w") as out:
		out.write(text)
	path.chmod(0o600)


def dev_password(ws: Workspace) -> str | None:
	path = ws.machine.dev_password_file
	return path.read_text().split("\n", 1)[0].rstrip("\r") if path else None


def actor_password(run: Run, ws: Workspace, app: App) -> str:
	"""The password every seeded actor of the app shares: one per run, or the person's dev password file."""
	if app.auth and app.auth.password == "dev_password_file":
		password = dev_password(ws)
		if not password:
			raise Refused(RefusalCode.not_configured, "auth.password is dev_password_file but the machine file names no dev_password_file")
		return password
	return services.secret(run, "actor_password")


def known(run: Run, ws: Workspace) -> list[str]:
	"""Every secret value the run holds now: its secret files, saved sessions, and the dev password if configured."""
	values = []
	root = run.folder / "secrets"
	for path in sorted(root.iterdir()) if root.is_dir() else []:
		if path.name.startswith(SESSION_PREFIX):
			session = Session.model_validate_json(path.read_text())
			values += [session.value, *session.parts]
		elif path.is_file():
			values.append(path.read_text().strip())
	if password := dev_password(ws):
		values.append(password)
	return values


def _authority(match: re.Match) -> str:
	return "://[hidden]@" if match.group(0).startswith("://") else HIDDEN


def redact(text: str, values: list[str]) -> str:
	"""Hide known values, then header values, bearer tokens, JWTs and other secret-shaped strings."""
	for value in sorted({v for v in values if len(v) >= MIN_LEN}, key=len, reverse=True):
		text = text.replace(value, HIDDEN)
	text = HEADER.sub(lambda m: m.group(1) + m.group(2) + HIDDEN, text)
	text = BEARER.sub(lambda m: m.group(1) + HIDDEN, text)
	text = JWT.sub(HIDDEN, text)
	return SECRET_VALUE.sub(_authority, text)


def redact_file(path: Path, values: list[str]) -> None:
	if path.is_file():
		text = path.read_text(errors="replace")
		clean = redact(text, values)
		if clean != text:
			path.write_text(clean)
