"""Test suites as CI runs them, read from a checkout's GitHub Actions workflows.

A suite is one job with test steps, once per matrix combination. It keeps the steps' commands and literal env with
`${{ matrix.* }}` and `${{ env.* }}` resolved. Secrets are left out by name. Any other expression stays unresolved and
is listed, so a suite that needs one is refused instead of run with a guess.
"""

import itertools
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel

from gatekeeper_tools.model import RefusalCode, Refused

TEST_RUN = re.compile(
	r"\b(pytest|jest|vitest|playwright test|(?:pnpm|npm|yarn|bun) (?:run )?test\b|go test|cargo test|rspec|phpunit|manage\.py test)"
)
SETUP_RUN = re.compile(r"\b(psql|createdb|migrat\w*|seed\w*|install|sync)\b", re.IGNORECASE)
EXPR = re.compile(r"\$\{\{\s*(.*?)\s*\}\}")
TERNARY = re.compile(r"^matrix\.(\w+)\s*(==|!=)\s*'([^']*)'\s*&&\s*'([^']*)'\s*\|\|\s*'([^']*)'$")
CONDITION = re.compile(r"^matrix\.(\w+)\s*(==|!=)\s*'([^']*)'$")
ALWAYS_TRUE = {"always()", "success()", "!cancelled()"}


class Step(BaseModel):
	name: str
	kind: Literal["setup", "test"]
	run: str
	cwd: str
	env: dict[str, str]
	unresolved: list[str] = []


class Suite(BaseModel):
	id: str
	services: dict[str, str]
	steps: list[Step]
	secrets: list[str]
	not_run: list[str]

	@property
	def unresolved(self) -> list[str]:
		return [f"{s.name}: {e}" for s in self.steps for e in s.unresolved]


def _expr(expr: str, matrix: dict, env: dict[str, str]) -> str | None:
	if m := re.fullmatch(r"matrix\.(\w+)", expr):
		return str(matrix[m.group(1)]) if m.group(1) in matrix else None
	if m := re.fullmatch(r"env\.(\w+)", expr):
		return env.get(m.group(1))
	if m := TERNARY.fullmatch(expr):
		key, op, value, yes, no = m.groups()
		return yes if (str(matrix.get(key)) == value) == (op == "==") else no
	return None


def resolve(text: str, matrix: dict, env: dict[str, str]) -> tuple[str, list[str]]:
	"""Replace the expressions it can. Returns the text and the expressions it could not."""
	left: list[str] = []

	def one(m: re.Match) -> str:
		value = _expr(m.group(1), matrix, env)
		if value is None:
			left.append(m.group(0))
			return m.group(0)
		return value

	return EXPR.sub(one, text), left


def condition(raw, matrix: dict) -> bool | None:
	"""True or False for the conditions it can read, None for the rest."""
	if raw is None:
		return True
	text = str(raw).strip()
	if text.startswith("${{") and text.endswith("}}"):
		text = text[3:-2].strip()
	if text in ALWAYS_TRUE:
		return True
	if m := CONDITION.fullmatch(text):
		key, op, value = m.groups()
		return (str(matrix.get(key)) == value) == (op == "==")
	return None


def combinations(matrix) -> list[dict]:
	"""GitHub's matrix expansion: the product of list keys, minus exclude, then include extends or adds."""
	if not isinstance(matrix, dict):
		return [{}]
	keys = [k for k, v in matrix.items() if k not in ("include", "exclude") and isinstance(v, list)]
	out = [dict(zip(keys, values, strict=True)) for values in itertools.product(*(matrix[k] for k in keys))]
	out = [c for c in out if not any(all(c.get(k) == v for k, v in ex.items()) for ex in matrix.get("exclude") or [])]
	for extra in matrix.get("include") or []:
		hits = [c for c in out if keys and all(c.get(k) == v for k, v in extra.items() if k in keys)]
		for c in hits:
			c.update({k: v for k, v in extra.items() if k not in keys})
		if not hits:
			out.append(dict(extra))
	return out or [{}]


def _env(raw: dict | None, matrix: dict, base: dict[str, str], secrets: list[str], src: str) -> tuple[dict[str, str], list[str]]:
	env, left = dict(base), []
	for key, value in (raw or {}).items():
		text = str(value)
		if "secrets." in text:
			secrets.append(f"{key} ({src})")
			env.pop(key, None)
			continue
		text, missing = resolve(text, matrix, env)
		if missing:
			left += [f"env {key} = {m}" for m in missing]
			env.pop(key, None)
		else:
			env[key] = text
	return env, left


def _default_cwd(*levels: dict) -> str:
	for level in levels:
		if cwd := ((level.get("defaults") or {}).get("run") or {}).get("working-directory"):
			return str(cwd)
	return "."


def _job_suites(stem: str, doc: dict, job_id: str, job: dict) -> list[Suite]:
	raw_steps = [s for s in job.get("steps") or [] if isinstance(s, dict)]
	last_test = max((i for i, s in enumerate(raw_steps) if TEST_RUN.search(str(s.get("run", "")))), default=None)
	if last_test is None:
		return []
	suites = []
	for matrix in combinations((job.get("strategy") or {}).get("matrix")):
		secrets: list[str] = []
		not_run: list[str] = []
		runs = condition(job.get("if"), matrix)
		if runs is False:
			continue
		if runs is None:
			not_run.append(f"job condition not evaluated: {job['if']}")
		wf_env, wf_left = _env(doc.get("env"), matrix, {}, secrets, f"{stem}:env")
		job_env, job_left = _env(job.get("env"), matrix, wf_env, secrets, f"{stem}:{job_id}:env")
		steps = []
		for i, raw in enumerate(raw_steps[: last_test + 1]):
			name = str(raw.get("name") or raw.get("uses") or (str(raw.get("run", "")).splitlines() or [f"step {i}"])[0][:60])
			run = str(raw.get("run", ""))
			kind = "test" if TEST_RUN.search(run) else "setup" if run and SETUP_RUN.search(f"{name}\n{run}") else None
			if kind is None:
				not_run.append(f"{name}: {'action' if raw.get('uses') else 'not a test or setup step'}")
				continue
			ok = condition(raw.get("if"), matrix)
			if ok is not True:
				not_run.append(f"{name}: {'condition false' if ok is False else 'condition not evaluated'}: {raw.get('if')}")
				continue
			env, left = _env(raw.get("env"), matrix, job_env, secrets, f"{stem}:{job_id}:step {i}")
			command, missing = resolve(run, matrix, env)
			cwd = raw.get("working-directory") or _default_cwd(job, doc)
			steps.append(Step(name=name, kind=kind, run=command.strip(), cwd=str(cwd), env=env, unresolved=wf_left + job_left + left + missing))
		label = ",".join(f"{k}={v}" for k, v in matrix.items() if not isinstance(v, dict | list))
		suites.append(
			Suite(
				id=f"{stem}/{job_id}" + (f"[{label}]" if label else ""),
				services={name: str((svc or {}).get("image", "")) for name, svc in (job.get("services") or {}).items()},
				steps=steps,
				secrets=sorted(set(secrets)),
				not_run=not_run,
			)
		)
	return suites


def suites(checkout: Path) -> list[Suite]:
	found: list[Suite] = []
	for path in sorted((checkout / ".github" / "workflows").glob("*.y*ml")):
		try:
			doc = yaml.safe_load(path.read_text()) or {}
		except yaml.YAMLError as exc:
			raise Refused(RefusalCode.unreadable, f"{path.name} is not valid YAML: {exc}") from exc
		for job_id, job in (doc.get("jobs") or {}).items():
			if isinstance(job, dict):
				found += _job_suites(path.stem, doc, str(job_id), job)
	return found
