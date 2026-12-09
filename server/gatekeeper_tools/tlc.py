"""TLC model checks under a heap cap, a time limit and a disk cap on TLC's state folder.

Each check runs in its own folder of the run. TLC's state folder lives there and is deleted after every check, whatever
the outcome. When it grows past the disk cap, TLC is killed and its output is kept.
"""

import os
import re
import shutil
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from gatekeeper_tools import artifacts, procenv, runners
from gatekeeper_tools.model import Artifact, RefusalCode, Refused, Run

NO_ERROR = "Model checking completed. No error has been found"
VIOLATED = re.compile(r"^Error: (Invariant (\S+) is violated|Temporal properties were violated|Deadlock reached|Action property (\S+) is violated)", re.MULTILINE)
TRACE_LINES = 120


class Status(StrEnum):
	no_error = "no_error"
	violation = "violation"
	timeout = "timeout"


@dataclass(frozen=True)
class Check:
	status: Status
	cfg: Path
	out: Path
	error: str  # the violation line, or empty
	prop: str | None  # the violated invariant or action property, when TLC names one
	trace: str
	seconds: float
	result: Artifact
	log: Artifact


def size(folder: Path) -> int:
	total = 0
	for path in folder.rglob("*"):
		try:
			total += path.stat().st_size if path.is_file() else 0
		except OSError:
			continue
	return total


def check(run: Run, java: Path, jar: Path, spec: Path, cfg: Path, timeout: float, disk_mb: int, heap_mb: int, workers: int) -> Check:
	out = runners.folder(run, "tla", cfg.stem)
	for module in spec.parent.glob("*.tla"):
		shutil.copy(module, out / module.name)
	(out / "tmp").mkdir()
	states = out / "states"
	cmd = [str(java), f"-Xmx{heap_mb}m", "-XX:+UseSerialGC", f"-Djava.io.tmpdir={out / 'tmp'}", "-cp", str(jar), "tlc2.TLC",
		"-workers", str(workers), "-metadir", str(states), "-config", str(cfg), spec.name]
	env = {k: os.environ[k] for k in procenv.BASE_KEYS if k in os.environ}
	cap = disk_mb * 1024 * 1024
	ran = runners.run(cmd, out, env, out / "tlc.out", timeout, lambda: "disk_cap" if size(states) > cap else None)
	shutil.rmtree(states, ignore_errors=True)
	shutil.rmtree(out / "tmp", ignore_errors=True)
	text = (out / "tlc.out").read_text(errors="replace")
	log = artifacts.write(out / "tlc.out", text, [])
	if ran.stopped == "disk_cap":
		raise Refused(RefusalCode.disk_cap, f"TLC's state folder passed {disk_mb} MB on {cfg.name}, so TLC was stopped and states/ deleted. "
			f"Its output is kept at {log.path}. Shrink the constants or raise disk_cap_mb.")
	violated = VIOLATED.search(text)
	if ran.stopped == "timeout":
		status = Status.timeout
	elif NO_ERROR in text:
		status = Status.no_error
	elif violated and "State 1:" in text:
		status = Status.violation
	else:
		lines = text.strip().splitlines()
		first = next((line for line in lines if "rror" in line), lines[-1] if lines else "no output")
		raise Refused(RefusalCode.command_failed, f"TLC could not check {spec.name} with {cfg.name} (exit {ran.code}): {first[:200]}. Output: {log.path}")
	trace = ""
	if status is Status.violation:
		lines = text[violated.start():].splitlines()
		end = next((i for i, line in enumerate(lines) if re.match(r"^\d+ states generated", line)), len(lines))
		trace = "\n".join(lines[:min(end, TRACE_LINES)])
	head = f"# TLC: {status}\n\nSpec {spec.name}, config {cfg.name}, {ran.seconds:.1f} s.\n"
	result = artifacts.write(out / "result.md", head + (f"\n## Counterexample\n\n```\n{trace}\n```\n" if trace else ""), [])
	prop = next((g for g in violated.groups()[1:] if g), None) if violated else None
	return Check(status, cfg, out, violated.group(1) if violated else "", prop, trace, ran.seconds, result, log)


def line_of(spec: Path, name: str | None) -> int:
	if name:
		for i, line in enumerate(spec.read_text(errors="replace").splitlines(), 1):
			if re.match(rf"^\s*{re.escape(name)}\s*(\(.*\))?\s*==", line):
				return i
	return 1


def label(main: Check, negative: Check | None) -> str:
	if main.status is not Status.no_error:
		return {Status.violation: "violation", Status.timeout: "timeout: inconclusive, shrink the constants"}[main.status]
	if negative is None:
		return "unchecked model: no negative config was run, so nothing shows the invariants can fail"
	return {
		Status.violation: "no error found under these constants; the negative config fails as it should",
		Status.no_error: "vacuous: the negative config passed too, so the invariants do not test the guard",
		Status.timeout: "unchecked model: the negative config timed out",
	}[negative.status]


def candidate(run: Run, repo: str, head: str, spec: Path, main: Check) -> dict:
	what = main.prop or main.error
	key = f"{runners.rel(run, spec)}|{runners.rel(run, main.cfg)}|{what}"
	steps = len(re.findall(r"^State \d+:", main.trace, re.MULTILINE))
	return runners.candidate(
		id=runners.ids(run, "TLA", [key])[key],
		title=f"{what} in {spec.stem} under {main.cfg.name}",
		check=["TLA-MODEL"],
		owning_area="architecture",
		repo=repo,
		location={"path": runners.rel(run, spec), "line": line_of(spec, main.prop), "on_diff": False},
		severity={"code": "P2"},
		trigger=f"TLC counterexample of {steps} state(s); turn each step into the code path it stands for. {main.trace[:1500]}",
		failure=main.error,
		fix="Make the transition the trace takes keep the property, or show which modelling assumption is wrong.",
		missing_test={"where": "a sequence test next to the code the spec models", "input": "the counterexample's steps, in order",
			"assert": f"{what} holds after every step"},
		verification="read",
		proven_at={repo: head},
		proof=[{"path": runners.rel(run, Path(main.result.path))}, {"path": runners.rel(run, Path(main.log.path))}, {"path": runners.rel(run, spec)}],
	)
