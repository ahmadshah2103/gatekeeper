"""GitHub Actions workflows read as data: the jobs, the check names they report, and the commands their steps run."""

import itertools
import re
from dataclasses import dataclass, field

from gatekeeper_tools.scan.checkout import App, Checkout, Located

CD_PREFIX = re.compile(r"^cd\s+([\w./-]+)\s*&&\s*")
MAX_COMBOS = 24


@dataclass(frozen=True)
class Step:
	file: str
	line: int
	job: str
	cmd: str
	workdir: str


@dataclass
class Job:
	file: str
	line: int
	id: str
	checks: list[str]
	steps: list[Step] = field(default_factory=list)
	uses: list[str] = field(default_factory=list)
	services: dict[str, tuple[str, int]] = field(default_factory=dict)


def _dir(raw: str | None) -> str:
	d = re.sub(r"^\$\{\{\s*github\.workspace\s*\}\}/?", "", (raw or "").strip()).removeprefix("./").strip("/")
	return d or "."


def _line(value, fallback: int) -> int:
	return value.line if isinstance(value, Located) else fallback


def _check_names(job_id: str, job: dict) -> list[str]:
	"""The names GitHub gives the job's check runs: its name, once per matrix combination."""
	name = str(job.get("name") or job_id)
	matrix = (job.get("strategy") or {}).get("matrix")
	if not isinstance(matrix, dict):
		return [name]
	axes = {k: v for k, v in matrix.items() if k not in ("include", "exclude") and isinstance(v, list)}
	combos = [dict(zip(axes, values, strict=True)) for values in itertools.islice(itertools.product(*axes.values()), MAX_COMBOS)]
	combos += [i for i in matrix.get("include") or [] if isinstance(i, dict) and not set(i) & set(axes)]
	if not combos:
		return [name]
	if "${{" in name:
		return [re.sub(r"\$\{\{\s*matrix\.(\w+)\s*\}\}", lambda m, c=c: str(c.get(m[1], "")), name) for c in combos]
	return [f"{name} ({', '.join(str(v) for v in c.values())})" for c in combos]


def jobs(co: Checkout) -> list[Job]:
	out = []
	for rel, wf in co.workflows():
		default_dir = _dir(((wf.get("defaults") or {}).get("run") or {}).get("working-directory"))
		for job_id, job in (wf.get("jobs") or {}).items():
			if not isinstance(job, dict):
				continue
			j = Job(file=rel, line=_line(job_id, 1), id=str(job_id), checks=_check_names(str(job_id), job))
			job_dir = _dir(((job.get("defaults") or {}).get("run") or {}).get("working-directory")) if job.get("defaults") else default_dir
			for key, svc in (job.get("services") or {}).items():
				image = svc.get("image") if isinstance(svc, dict) else svc
				if isinstance(image, str):
					j.services[str(key)] = (image, _line(image, j.line))
			for step in job.get("steps") or []:
				if not isinstance(step, dict):
					continue
				if isinstance(uses := step.get("uses"), str):
					j.uses.append(uses)
				run = step.get("run")
				if not isinstance(run, str):
					continue
				workdir = _dir(step["working-directory"]) if step.get("working-directory") else job_dir
				for i, raw in enumerate(run.splitlines()):
					cmd = raw.strip()
					if not cmd or cmd.startswith("#"):
						continue
					step_dir = workdir
					while m := CD_PREFIX.match(cmd):
						step_dir = _dir(m[1] if step_dir == "." else f"{step_dir}/{m[1]}")
						cmd = cmd[m.end() :]
					j.steps.append(Step(rel, _line(run, j.line) + i, str(job_id), cmd, step_dir))
			out.append(j)
	return out


def steps_for(co: Checkout, app: App, kind: str, pattern: re.Pattern) -> list[Step]:
	"""Steps in the app's folder whose command matches. A step in the repo root counts for a nested app only when no
	app sits at the root and this is the one app of its kind (python or node)."""
	if kind not in app.ecosystems:
		return []
	alone = not any(a.dir == "." for a in co.apps) and [a for a in co.apps if kind in a.ecosystems] == [app]
	return [s for j in jobs(co) for s in j.steps if pattern.search(s.cmd) and (s.workdir == app.dir or (alone and s.workdir == "."))]
