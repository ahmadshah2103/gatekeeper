"""What a scanner returns: facts about one repo, each with its evidence and a status.

A fact's `field` is the dotted config path it proposes a value for (`apps.backend.build.install`). Facts the config has
no key for yet use a path of the same shape (`apps.backend.languages`, `branch_rules.required_reviews`).

- found: the value is written in a file, or GitHub's API answered it.
- inferred: a rule derived the value from evidence. A person looks before it counts.
- ask: nothing backs a value. `value` is empty, `question` says what to ask, and `candidates` holds any suggestions,
  the first being the default. Evidence on an ask explains why it is asked.
"""

import json
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator


class Status(StrEnum):
	found = "found"
	inferred = "inferred"
	ask = "ask"


class Evidence(BaseModel):
	"""A file and line in the checkout, or the GitHub API path that answered. `text` is what it says there."""

	model_config = ConfigDict(frozen=True)
	file: str | None = None
	line: int | None = None
	api: str | None = None
	text: str

	@model_validator(mode="after")
	def _points_somewhere(self):
		if not (self.api or (self.file and self.line)):
			raise ValueError("evidence needs a file and line, or an API path")
		return self


class Fact(BaseModel):
	model_config = ConfigDict(frozen=True)
	scanner: str
	field: str
	status: Status
	value: Any = None
	evidence: list[Evidence] = []
	question: str | None = None
	candidates: list[Any] = []

	@model_validator(mode="after")
	def _backed_or_asked(self):
		if self.status is Status.ask:
			if self.value is not None or not self.question:
				raise ValueError(f"{self.field}: an ask has a question and no value")
		elif self.value is None or not self.evidence:
			raise ValueError(f"{self.field}: a {self.status} value needs evidence")
		return self


class ScannerError(BaseModel):
	scanner: str
	reason: str


class ScanResult(BaseModel):
	version: Literal[1] = 1
	repo: str
	path: str
	head: str | None
	facts: list[Fact]
	errors: list[ScannerError] = []

	def get(self, field: str) -> Fact | None:
		return next((f for f in self.facts if f.field == field), None)


class Scanner:
	"""Builds the facts of one scanner, so each call names the scanner once."""

	def __init__(self, name: str):
		self.name = name

	def found(self, field: str, value: Any, evidence: list[Evidence]) -> Fact:
		return Fact(scanner=self.name, field=field, status=Status.found, value=value, evidence=evidence)

	def inferred(self, field: str, value: Any, evidence: list[Evidence]) -> Fact:
		return Fact(scanner=self.name, field=field, status=Status.inferred, value=value, evidence=evidence)

	def ask(self, field: str, question: str, candidates: list | None = None, evidence: list[Evidence] | None = None) -> Fact:
		return Fact(scanner=self.name, field=field, status=Status.ask, question=question, candidates=candidates or [], evidence=evidence or [])

	def one(self, field: str, status: Status, options: list[tuple[Any, Evidence]], question: str) -> Fact:
		"""One distinct value gets `status` with all its evidence. Several become an ask that lists each; none, a bare ask."""
		merged: dict[str, tuple[Any, list[Evidence]]] = {}
		for value, ev in options:
			merged.setdefault(json.dumps(value, sort_keys=True), (value, []))[1].append(ev)
		if len(merged) == 1:
			value, evidence = next(iter(merged.values()))
			return Fact(scanner=self.name, field=field, status=status, value=value, evidence=evidence)
		return self.ask(field, question, candidates=[v for v, _ in merged.values()], evidence=[e for _, ev in merged.values() for e in ev])
