"""Build commands: install, build and start for each app, from CI steps, package scripts, Procfiles and lockfiles.

A command a CI step runs is found. A command made from a convention (a lockfile, a package script, a framework's
usual server) is inferred. Several different CI commands for one slot become an ask that lists them.
"""

import re

from gatekeeper_tools.config import Role
from gatekeeper_tools.github import GitHub
from gatekeeper_tools.scan.checkout import App, Checkout, env_examples, package_manager, runner_prefix, source
from gatekeeper_tools.scan.facts import Fact, Scanner, Status
from gatekeeper_tools.scan.stack import app_entry
from gatekeeper_tools.scan.workflows import steps_for

BUILD = Scanner("build")
INSTALL = {
	"python": re.compile(r"^(uv sync\b|poetry install\b|pipenv (install|sync)\b|pdm (install|sync)\b|pip3? install\b.*(-r\s|-e\s|\s\.(\[|\s|$)))"),
	"node": re.compile(r"^(pnpm (i|install)\b|npm (ci|install|i)\b(?!.*\s-g\b)|yarn( install)?(\s+--[\w-]+)*$|bun install\b)"),
}
BUILD_CMD = re.compile(r"^((pnpm|npm|yarn|bun)( run)? build\b|(npx |pnpm exec )?(next|vite) build\b)")
HEALTH = re.compile(r"""(?:\.(?:get|head|route|api_route)|\bpath)\(\s*["'](/?(?:api/)?(?:health|healthz|healthcheck|ping|status)/?)["']""")
LOCK_INSTALL = {"pnpm": "pnpm install --frozen-lockfile", "npm": "npm ci", "yarn": "yarn install --frozen-lockfile", "bun": "bun install --frozen-lockfile"}


def scan(co: Checkout, gh: GitHub | None) -> list[Fact]:
	facts = []
	for app in co.apps:
		prefix = f"apps.{app.name}.build"
		facts.append(_install(co, app, prefix))
		if fact := _build(co, app, prefix):
			facts.append(fact)
		if app.role.serves:
			facts += _processes(co, app, prefix)
		if examples := env_examples(co, app):
			facts.append(BUILD.found(f"{prefix}.env_files", examples, [co.ev(e, 1, f"{e} is committed") for e in examples]))
	return facts


def _install(co: Checkout, app: App, prefix: str) -> Fact:
	field = f"{prefix}.install"
	from_ci = [(s.cmd, co.ev(s.file, s.line)) for kind, pat in INSTALL.items() for s in steps_for(co, app, kind, pat)]
	if from_ci:
		return BUILD.one(field, Status.found, from_ci, "CI installs this app in more than one way. Which install should a review run?")
	if "node" in app.ecosystems and (pm := package_manager(co, app)):
		return BUILD.inferred(field, LOCK_INSTALL[pm[0]], [pm[1]])
	if "python" in app.ecosystems:
		if runner := runner_prefix(co, app):
			cmd = "uv sync --frozen" if runner[0].startswith("uv") else "poetry install"
			return BUILD.inferred(field, cmd, [runner[1]])
		if co.exists(req := app.rel("requirements.txt")):
			return BUILD.inferred(field, "pip install -r requirements.txt", [co.ev(req, 1, "requirements.txt is committed")])
	return BUILD.ask(field, "How is this app installed? No CI step or lockfile says.")


def _build(co: Checkout, app: App, prefix: str) -> Fact | None:
	field = f"{prefix}.build"
	from_ci = [(s.cmd, co.ev(s.file, s.line)) for s in steps_for(co, app, "node", BUILD_CMD)]
	if from_ci:
		return BUILD.one(field, Status.found, from_ci, "CI builds this app in more than one way. Which build should a review run?")
	pkg = app.rel("package.json")
	if co.exists(pkg) and "build" in (co.json(pkg).get("scripts") or {}):
		pm = (package_manager(co, app) or ("npm", None))[0]
		return BUILD.inferred(field, f"{pm} run build" if pm == "npm" else f"{pm} build", [co.ev(pkg, co.line_of(pkg, '"build"') or 1)])
	return None


def _processes(co: Checkout, app: App, prefix: str) -> list[Fact]:
	field = f"{prefix}.processes"
	procfile = app.rel("Procfile")
	if co.exists(procfile):
		entries = [(n, re.match(r"^([\w-]+):\s*(.+)$", ln)) for n, ln in enumerate(co.lines(procfile), 1)]
		procs = {m[1].lower(): {"cmd": re.sub(r"\$\{?PORT\}?", "${PORT}", m[2].strip())} for _, m in entries if m}
		if procs:
			return [BUILD.inferred(field, procs, [co.ev(procfile, n) for n, m in entries if m]), *_health(co, app, field)]
	cmd = _start(co, app)
	if cmd is None:
		return [BUILD.ask(field, "What command starts this app's server? Use ${PORT} for its port.")]
	return [BUILD.inferred(field, {"web": {"cmd": cmd[0]}}, cmd[1]), *_health(co, app, field)]


def _start(co: Checkout, app: App):
	"""A framework's usual server command, with the dependency or script it rests on."""
	run = runner_prefix(co, app)
	pre, pre_ev = (run[0], [run[1]]) if run else ("", [])
	if "fastapi" in app.deps and "uvicorn" in app.deps:
		entry = _fastapi_entry(co, app)
		if entry:
			return f"{pre}uvicorn {entry[0]} --host 127.0.0.1 --port ${{PORT}}", [app.deps["uvicorn"].evidence, entry[1], *pre_ev]
	if "django" in app.deps and co.exists(manage := app.rel("manage.py")):
		return f"{pre}python manage.py runserver 127.0.0.1:${{PORT}}", [co.ev(manage, 1, "manage.py is committed"), *pre_ev]
	pkg = app.rel("package.json")
	if app.role is Role.frontend and co.exists(pkg) and "start" in (co.json(pkg).get("scripts") or {}):
		pm = (package_manager(co, app) or ("npm", None))[0]
		return f"{pm} start", [co.ev(pkg, co.line_of(pkg, '"start"') or 1)]
	return None


def _fastapi_entry(co: Checkout, app: App):
	fact = app_entry(co, app, "fastapi")
	return (fact.value, fact.evidence[0]) if fact and fact.status is not Status.ask else None


def _health(co: Checkout, app: App, field: str) -> list[Fact]:
	if app.role is not Role.backend:
		return []
	options = [("/" + m[1].lstrip("/"), co.ev(rel, n)) for rel, n, m in source(co, HEALTH, app.dir)]  # a trailing slash is part of a Django path
	if not options:
		return []
	return [BUILD.one(f"{field}.web.health_path", Status.inferred, options, "Which path answers when the server is up?")]
