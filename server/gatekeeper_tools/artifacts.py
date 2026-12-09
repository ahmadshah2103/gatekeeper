"""Writing tool output to files. Tools return the path, hash, size, and a capped preview, never the full text.

Every write passes the secrets filter, so a file holds no value the caller named and nothing shaped like a secret.
"""

import hashlib
from pathlib import Path

from gatekeeper_tools import secrets
from gatekeeper_tools.model import Artifact

PREVIEW_CHARS = 1500


def write(path: Path, text: str, hide: list[str]) -> Artifact:
	text = secrets.redact(text, hide)
	path.parent.mkdir(parents=True, exist_ok=True)
	tmp = path.with_suffix(path.suffix + ".tmp")
	tmp.write_text(text)
	tmp.replace(path)
	data = text.encode()
	return Artifact(path=str(path), sha256=hashlib.sha256(data).hexdigest(), bytes=len(data), preview=text[:PREVIEW_CHARS])
