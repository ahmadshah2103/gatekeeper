"""GitHub through the person's own `gh` login. The only boundary where GitHub JSON is parsed.

Every call is a read except `post_review`, the one GitHub write in the server.
"""

import json
import os
import subprocess
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import quote

from pydantic import BaseModel

from gatekeeper_tools.model import PrRef, PrState, RefusalCode, Refused


class FileStat(BaseModel):
	path: str
	changes: int


class CommitInfo(BaseModel):
	sha: str
	parents: int


class Compare(BaseModel):
	status: Literal["ahead", "behind", "diverged", "identical"]
	commits: list[CommitInfo]
	files: list[FileStat]


class PrFile(BaseModel):
	"""One file of a PR. `patch` is None for binary files and for diffs GitHub does not return."""

	path: str
	patch: str | None = None
	status: str = "modified"


class CheckRun(BaseModel):
	"""One check run on a commit. For GitHub Actions, `id` is also the job id."""

	id: int
	name: str
	head_sha: str
	status: str
	conclusion: str | None = None
	details_url: str | None = None


class JobStep(BaseModel):
	name: str
	conclusion: str | None = None


class Job(BaseModel):
	id: int
	name: str
	head_sha: str
	steps: list[JobStep] = []


class Review(BaseModel):
	id: int
	url: str
	body: str = ""


class BranchRule(BaseModel):
	"""One rule the rulesets API says applies to a branch, e.g. `pull_request` or `required_status_checks`."""

	type: str
	parameters: dict = {}
	ruleset_id: int | None = None


class GitHub(Protocol):
	def pr(self, ref: PrRef) -> PrState: ...
	def compare(self, repo: str, base: str, head: str) -> Compare: ...
	def commit_files(self, repo: str, sha: str) -> list[FileStat]: ...
	def pr_files(self, ref: PrRef) -> list[PrFile]: ...
	def login(self) -> str: ...
	def reviews(self, ref: PrRef) -> list[Review]: ...
	def post_review(self, ref: PrRef, request: str) -> Review: ...
	def check_runs(self, repo: str, sha: str) -> list[CheckRun]: ...
	def job(self, repo: str, job_id: int) -> Job: ...
	def job_log(self, repo: str, job_id: int) -> str: ...
	def default_branch(self, repo: str) -> str: ...
	def branch_rules(self, repo: str, branch: str) -> list[BranchRule]: ...
	def branch_protected(self, repo: str, branch: str) -> bool: ...


class GhCli:
	def _raw(self, path: str) -> str:
		proc = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=120, check=False)
		if proc.returncode != 0:
			raise Refused(RefusalCode.unreadable, f"gh api {path} failed: {proc.stderr.strip()[:300]}")
		return proc.stdout

	def _api(self, path: str) -> dict:
		return json.loads(self._raw(path))

	def pr(self, ref: PrRef) -> PrState:
		d = self._api(f"repos/{ref.repo}/pulls/{ref.number}")
		return PrState(
			repo=ref.repo,
			number=ref.number,
			head_sha=d["head"]["sha"],
			base_sha=d["base"]["sha"],
			head_ref=d["head"]["ref"],
			base_ref=d["base"]["ref"],
			author=d["user"]["login"],
		)

	def compare(self, repo: str, base: str, head: str) -> Compare:
		d = self._api(f"repos/{repo}/compare/{base}...{head}")
		return Compare(
			status=d["status"],
			commits=[CommitInfo(sha=c["sha"], parents=len(c["parents"])) for c in d["commits"]],
			files=[FileStat(path=f["filename"], changes=f["changes"]) for f in d.get("files", [])],
		)

	def commit_files(self, repo: str, sha: str) -> list[FileStat]:
		d = self._api(f"repos/{repo}/commits/{sha}")
		return [FileStat(path=f["filename"], changes=f["changes"]) for f in d.get("files", [])]

	def pr_files(self, ref: PrRef) -> list[PrFile]:
		files: list[PrFile] = []
		for page in range(1, 31):
			batch = self._api(f"repos/{ref.repo}/pulls/{ref.number}/files?per_page=100&page={page}")
			files += [PrFile(path=f["filename"], patch=f.get("patch"), status=f["status"]) for f in batch]
			if len(batch) < 100:
				break
		return files

	def login(self) -> str:
		return self._api("user")["login"]

	def reviews(self, ref: PrRef) -> list[Review]:
		found: list[Review] = []
		for page in range(1, 31):
			batch = self._api(f"repos/{ref.repo}/pulls/{ref.number}/reviews?per_page=100&page={page}")
			found += [Review(id=r["id"], url=r["html_url"], body=r.get("body") or "") for r in batch]
			if len(batch) < 100:
				break
		return found

	def post_review(self, ref: PrRef, request: str) -> Review:
		"""One review through the reviews API. The request goes on stdin, never on argv."""
		path = f"repos/{ref.repo}/pulls/{ref.number}/reviews"
		cmd = ["gh", "api", "--method", "POST", path, "--input", "-"]
		proc = subprocess.run(cmd, input=request, capture_output=True, text=True, timeout=60, check=False)
		if proc.returncode != 0:
			raise Refused(RefusalCode.command_failed, f"posting to {path} failed: {proc.stderr.strip()[:300]}")
		d = json.loads(proc.stdout)
		return Review(id=d["id"], url=d["html_url"], body=d.get("body") or "")

	def check_runs(self, repo: str, sha: str) -> list[CheckRun]:
		runs: list[CheckRun] = []
		for page in range(1, 11):
			batch = self._api(f"repos/{repo}/commits/{quote(sha, safe='')}/check-runs?per_page=100&page={page}")["check_runs"]
			runs += [CheckRun.model_validate(c) for c in batch]
			if len(batch) < 100:
				break
		return runs

	def job(self, repo: str, job_id: int) -> Job:
		return Job.model_validate(self._api(f"repos/{repo}/actions/jobs/{job_id}"))

	def job_log(self, repo: str, job_id: int) -> str:
		return self._raw(f"repos/{repo}/actions/jobs/{job_id}/logs")

	def default_branch(self, repo: str) -> str:
		return self._api(f"repos/{repo}")["default_branch"]

	def branch_rules(self, repo: str, branch: str) -> list[BranchRule]:
		"""Rules from every active ruleset on the branch. Needs only read access, unlike classic protection."""
		rules: list[BranchRule] = []
		for page in range(1, 11):
			batch = self._api(f"repos/{repo}/rules/branches/{quote(branch, safe='')}?per_page=100&page={page}")
			rules += [BranchRule(type=r["type"], parameters=r.get("parameters") or {}, ruleset_id=r.get("ruleset_id")) for r in batch]
			if len(batch) < 100:
				break
		return rules

	def branch_protected(self, repo: str, branch: str) -> bool:
		return bool(self._api(f"repos/{repo}/branches/{quote(branch, safe='')}").get("protected"))


class FixtureGitHub:
	"""Answers from a JSON file, so tests can drive the real server process. Selected by GATEKEEPER_GITHUB_FIXTURE.

	Posts are appended to `<fixture>.posts.json` beside it, so tests can assert exactly what would be sent.
	"""

	def __init__(self, path: str):
		self.path = path
		self.posts_path = Path(path).with_suffix(".posts.json")

	def _data(self) -> dict:
		with open(self.path) as f:
			return json.load(f)

	def pr(self, ref: PrRef) -> PrState:
		key = f"{ref.repo}#{ref.number}"
		prs = self._data()["prs"]
		if key not in prs:
			raise Refused(RefusalCode.unreadable, f"{key} not readable")
		return PrState(repo=ref.repo, number=ref.number, **prs[key])

	def compare(self, repo: str, base: str, head: str) -> Compare:
		return Compare(**self._data()["compares"][f"{repo}:{base}...{head}"])

	def commit_files(self, repo: str, sha: str) -> list[FileStat]:
		return [FileStat(**f) for f in self._data()["commit_files"][f"{repo}:{sha}"]]

	def pr_files(self, ref: PrRef) -> list[PrFile]:
		return [PrFile(**f) for f in self._data().get("files", {}).get(f"{ref.repo}#{ref.number}", [])]

	def login(self) -> str:
		return self._data().get("login", "reviewer")

	def posts(self) -> list[dict]:
		return json.loads(self.posts_path.read_text()) if self.posts_path.exists() else []

	def reviews(self, ref: PrRef) -> list[Review]:
		key = f"{ref.repo}#{ref.number}"
		seeded = [Review(**r) for r in self._data().get("reviews", {}).get(key, [])]
		return seeded + [Review(**p["review"]) for p in self.posts() if p["pr"] == key]

	def post_review(self, ref: PrRef, request: str) -> Review:
		posts = self.posts()
		n = len(posts) + 1
		review = Review(id=n, url=f"https://github.com/{ref.repo}/pull/{ref.number}#pullrequestreview-{n}", body=json.loads(request)["body"])
		posts.append({"pr": f"{ref.repo}#{ref.number}", "request": request, "review": review.model_dump()})
		self.posts_path.write_text(json.dumps(posts))
		return review

	def check_runs(self, repo: str, sha: str) -> list[CheckRun]:
		return [CheckRun(**c) for c in self._data().get("check_runs", {}).get(f"{repo}@{sha}", [])]

	def _job_key(self, table: str, repo: str, job_id: int):
		key = f"{repo}#{job_id}"
		data = self._data().get(table, {})
		if key not in data:
			raise Refused(RefusalCode.unreadable, f"{table} {key} not readable")
		return data[key]

	def job(self, repo: str, job_id: int) -> Job:
		return Job(**self._job_key("jobs", repo, job_id))

	def job_log(self, repo: str, job_id: int) -> str:
		return self._job_key("job_logs", repo, job_id)

	def _keyed(self, section: str, key: str):
		data = self._data().get(section, {})
		if key not in data:
			raise Refused(RefusalCode.unreadable, f"{section} {key} not readable")
		return data[key]

	def default_branch(self, repo: str) -> str:
		return self._keyed("default_branches", repo)

	def branch_rules(self, repo: str, branch: str) -> list[BranchRule]:
		return [BranchRule(**r) for r in self._keyed("branch_rules", f"{repo}:{branch}")]

	def branch_protected(self, repo: str, branch: str) -> bool:
		return self._keyed("protected", f"{repo}:{branch}")


def default() -> GitHub:
	fixture = os.environ.get("GATEKEEPER_GITHUB_FIXTURE")
	return FixtureGitHub(fixture) if fixture else GhCli()
