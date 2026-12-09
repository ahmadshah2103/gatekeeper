"""Checkouts for builds. Each repo gets one bare mirror in the cache, and each run side gets a detached worktree of it.

The person's own clones are only read, as a local object source for the first mirror clone.
"""

import fcntl
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path

from gatekeeper_tools import settings
from gatekeeper_tools.model import RefusalCode, Refused, Run


def git(*args: str, cwd: Path | None = None) -> str:
	helper = ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"] if shutil.which("gh") else []
	out = subprocess.run(["git", *helper, *args], cwd=cwd, capture_output=True, text=True, check=False)
	if out.returncode != 0:
		raise Refused(RefusalCode.unreadable, f"git {args[0]} failed: {out.stderr.strip()[-600:]}")
	return out.stdout.strip()


def mirror_path(slug: str) -> Path:
	return settings.home() / "mirrors" / (slug.replace("/", "__") + ".git")


@contextmanager
def _locked(path: Path):
	path.parent.mkdir(parents=True, exist_ok=True)
	with open(path.with_suffix(".lock"), "w") as fd:
		fcntl.flock(fd, fcntl.LOCK_EX)
		yield


def fetch(slug: str, local_clone: Path, refs: dict[str, str]) -> Path:
	"""Make or update the mirror and fetch refs, given as {remote ref: local name under refs/gk/}."""
	mirror = mirror_path(slug)
	with _locked(mirror):
		if not mirror.exists():
			reference = ["--reference-if-able", str(local_clone), "--dissociate"] if (local_clone / ".git").exists() else []
			git("clone", "-q", "--bare", *reference, settings.git_remote(slug), str(mirror))
		specs = [f"+{remote}:refs/gk/{local}" for remote, local in refs.items()]
		git("fetch", "-q", "origin", *specs, cwd=mirror)
	return mirror


def has_commit(slug: str, sha: str) -> bool:
	return subprocess.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=mirror_path(slug), capture_output=True, check=False).returncode == 0


def path(run: Run, short: str, side: str) -> Path:
	return run.folder / "src" / f"{short}-{side}"


def checkout(run: Run, slug: str, short: str, side: str, sha: str) -> tuple[Path, bool]:
	"""A worktree of the mirror at sha. Returns its path and whether it moved or was made."""
	if not has_commit(slug, sha):
		raise Refused(RefusalCode.unreadable, f"{slug} has no commit {sha} after fetching the PR refs")
	tree = path(run, short, side)
	mirror = mirror_path(slug)
	with _locked(mirror):
		if tree.exists():
			if git("rev-parse", "HEAD", cwd=tree) == sha:
				return tree, False
			git("checkout", "-q", "-f", "--detach", sha, cwd=tree)
			return tree, True
		tree.parent.mkdir(parents=True, exist_ok=True)
		git("worktree", "add", "-q", "--detach", str(tree), sha, cwd=mirror)
	return tree, True


def changed(tree: Path, old: str, new: str) -> list[str]:
	return git("diff", "--name-only", old, new, cwd=tree).splitlines()
