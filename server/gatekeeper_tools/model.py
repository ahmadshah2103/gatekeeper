"""Core types shared by every tool. Tools parse raw input into these once, at the MCP boundary."""

import hashlib
import re
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

Sha = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
RepoSlug = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")]
RunId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*-r[0-9]+$", max_length=80)]
DB_SUFFIX = re.compile(r"^[a-z0-9_]{1,30}$")
PORTS_PER_RUN = 20
PORT_BASE = 20000
PORT_BLOCKS = 500
SERVICE_SLOTS = 10  # the first ports of a run's block go to containers, the rest to processes


class RunState(StrEnum):
	created = "created"
	prepped = "prepped"
	built = "built"
	healthy = "healthy"
	helpers = "helpers"
	merged = "merged"
	graded = "graded"
	drafted = "drafted"
	approved = "approved"
	posted = "posted"
	torn_down = "torn_down"


S = RunState
# A moved head sends a run back to `prepped` for the delta pass, from any state after it.
_REBUILD = {S.built, S.healthy, S.helpers, S.merged, S.graded, S.drafted, S.approved}
TRANSITIONS: dict[RunState, set[RunState]] = {
	S.created: {S.prepped},
	S.prepped: {S.built},
	S.built: {S.healthy},
	S.healthy: {S.helpers},
	S.helpers: {S.merged},
	S.merged: {S.graded},
	S.graded: {S.drafted},
	S.drafted: {S.drafted, S.approved},
	S.approved: {S.posted, S.drafted},
	S.posted: set(),
	S.torn_down: set(),
}
# An amended finding sends a graded run back to `merged`, so `verdict` and `draft_review` run again.
_REGRADE = {S.graded, S.drafted, S.approved}
for _state, _next in TRANSITIONS.items():
	if _state in _REGRADE:
		_next.add(S.merged)
	if _state in _REBUILD:
		_next.add(S.prepped)
	if _state is not S.torn_down:
		_next.add(S.torn_down)
ACTIVE = frozenset(RunState) - {S.posted, S.torn_down}


class RefusalCode(StrEnum):
	bad_state = "bad_state"
	busy = "busy"
	no_ports = "no_ports"
	not_found = "not_found"
	unreadable = "unreadable"
	bad_input = "bad_input"
	bad_config = "bad_config"
	not_configured = "not_configured"
	secret_in_config = "secret_in_config"
	unsupported = "unsupported"
	adapter_failed = "adapter_failed"
	no_elicitation = "no_elicitation"
	declined = "declined"
	cancelled = "cancelled"
	not_confirmed = "not_confirmed"
	service_failed = "service_failed"
	command_failed = "command_failed"
	unseen_sha = "unseen_sha"
	stale_proof = "stale_proof"
	bad_proof = "bad_proof"
	over_cap = "over_cap"
	ux_no_screenshot = "ux_no_screenshot"
	taste_graded = "taste_graded"
	pitfall_off_diff = "pitfall_off_diff"
	unknown_check = "unknown_check"
	areas_pending = "areas_pending"
	possible_duplicate = "possible_duplicate"
	ungraded = "ungraded"
	head_moved = "head_moved"
	hash_mismatch = "hash_mismatch"
	approval_mismatch = "approval_mismatch"
	own_pr = "own_pr"
	dotenv_present = "dotenv_present"
	tool_missing = "tool_missing"
	checksum_failed = "checksum_failed"
	disk_cap = "disk_cap"
	no_rules = "no_rules"
	gate_off = "gate_off"
	ci_mode = "ci_mode"
	read_only = "read_only"
	no_server = "no_server"


class Refusal(BaseModel):
	code: RefusalCode
	reason: str


class Artifact(BaseModel):
	path: str
	sha256: str
	bytes: int
	preview: str = ""


class ToolResult(BaseModel):
	"""What every tool returns. Large output goes to a file listed in `artifacts`."""

	ok: bool
	summary: str
	data: dict = {}
	artifacts: list[Artifact] = []
	refusal: Refusal | None = None


class Refused(Exception):
	"""Raised inside a tool; the MCP shell turns it into a refusing `ToolResult`."""

	def __init__(self, code: RefusalCode, reason: str):
		super().__init__(reason)
		self.refusal = Refusal(code=code, reason=reason)


class PrRef(BaseModel):
	model_config = ConfigDict(frozen=True)
	repo: RepoSlug
	number: int


class PrState(BaseModel):
	"""One PR as a run sees it at one checkpoint."""

	repo: RepoSlug
	number: int
	head_sha: Sha
	base_sha: Sha
	head_ref: str
	base_ref: str
	author: str


class Run(BaseModel):
	id: RunId
	workspace: str
	prs: list[PrState]
	state: RunState
	port_block: int
	folder: Path
	created_at: datetime

	@property
	def key8(self) -> str:
		return hashlib.sha256(self.id.encode()).hexdigest()[:8]

	@property
	def db_prefix(self) -> str:
		return f"gk_{self.key8}_"

	@property
	def ports(self) -> range:
		start = PORT_BASE + self.port_block * PORTS_PER_RUN
		return range(start, start + PORTS_PER_RUN)

	def db(self, suffix: str) -> "DbName":
		return DbName(self, suffix)


class ProcRow(BaseModel):
	"""A process a run started. Teardown kills by this pgid only, after checking the start time still matches."""

	run: str
	kind: str
	pgid: int
	lstart: str
	port: int | None
	log: str


class DbName(str):
	"""A database name that can only be built inside a run's prefix."""

	def __new__(cls, run: Run, suffix: str):
		if not DB_SUFFIX.match(suffix):
			raise Refused(RefusalCode.bad_input, f"DB suffix {suffix!r} must match {DB_SUFFIX.pattern}")
		return super().__new__(cls, run.db_prefix + suffix)

	@classmethod
	def parse(cls, run: Run, name: str) -> "DbName":
		if not name.startswith(run.db_prefix):
			raise Refused(RefusalCode.bad_input, f"{name!r} is outside run {run.id}'s prefix {run.db_prefix}")
		return cls(run, name[len(run.db_prefix):])
