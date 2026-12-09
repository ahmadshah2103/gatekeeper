"""Repos and pairing, the base branch, and each app's languages, frameworks, adapters and entry."""

import re
from pathlib import Path

from gatekeeper_tools.github import GitHub
from gatekeeper_tools.model import Refused
from gatekeeper_tools.scan.checkout import FRAMEWORKS, App, Checkout, source
from gatekeeper_tools.scan.facts import Evidence, Fact, Scanner, Status

REPOS = Scanner("repos")
LANGUAGES = Scanner("languages")
PAIR_FILES = re.compile(r"^(README[\w.]*|\.github/workflows/[^/]+\.ya?ml|(docker-)?compose[\w.-]*\.ya?ml|package\.json|\.gitmodules)$", re.IGNORECASE)


def base_branch(co: Checkout, gh: GitHub | None) -> tuple[str | None, Evidence | None, str]:
	"""(branch, evidence, why not). GitHub's default branch first, then the clone's origin HEAD."""
	why = "no GitHub access"
	if gh is not None:
		try:
			branch = gh.default_branch(co.slug)
			return branch, Evidence(api=f"repos/{co.slug}", text=f"default_branch: {branch}"), ""
		except Refused as exc:
			why = exc.refusal.reason
	head = co.root / ".git" / "refs" / "remotes" / "origin" / "HEAD"
	if head.is_file() and (m := re.match(r"ref: refs/remotes/origin/(\S+)", head.read_text())):
		return m[1], Evidence(file=".git/refs/remotes/origin/HEAD", line=1, text=m[0]), ""
	return None, None, why


def repos(co: Checkout, gh: GitHub | None) -> list[Fact]:
	facts = []
	if co.apps:
		value = {a.name: {"role": a.role.value, "dir": a.dir} for a in co.apps}
		evidence = [_app_evidence(co, a) for a in co.apps]
		facts.append(REPOS.inferred("apps", value, evidence))
	else:
		facts.append(REPOS.ask("apps", "No manifest names a web framework and no OpenAPI file was found. Which folders hold the apps, and what runs them?"))
	branch, ev, why = base_branch(co, gh)
	if branch and ev:
		facts.append((REPOS.found if ev.api else REPOS.inferred)("base_branch.default", branch, [ev]))
	else:
		facts.append(REPOS.ask("base_branch.default", f"Which branch do PRs target? GitHub did not say ({why}).", ["main"]))
	facts.append(_pairs(co))
	return facts


def _app_evidence(co: Checkout, app: App) -> Evidence:
	"""What makes the folder an app: its web framework, its OpenAPI file, or the line that makes it a package."""
	if app.frameworks or app.package:
		ev = app.package or app.frameworks[0].evidence
		return Evidence(file=ev.file, line=ev.line, text=f"{app.role.value} in {app.dir}: {ev.text}")
	return co.ev(app.specs[0], 1, f"{app.role.value} in {app.dir}: OpenAPI file {app.specs[0]}")


def _pairs(co: Checkout) -> Fact:
	"""Other repos of the same owner that this one names: a CI checkout, a compose build context, a README link."""
	owner, name = co.slug.split("/")
	ref = re.compile(rf"(?:github\.com[:/]|repository:\s*|(?<![\w/.-])){re.escape(owner)}/([A-Za-z0-9_.-]*[A-Za-z0-9_-])", re.IGNORECASE)
	seen: dict[str, Evidence] = {}
	for rel in co.files:
		if PAIR_FILES.match(rel):
			for n, line in enumerate(co.lines(rel), 1):
				for m in ref.finditer(line):
					other = m[1].removesuffix(".git")
					if other.lower() != name.lower():
						seen.setdefault(f"{owner}/{other}", co.ev(rel, n))
	if seen:
		return REPOS.inferred("pairs_with", [{"repo": r} for r in sorted(seen)], list(seen.values()))
	return REPOS.ask("pairs_with", "Does this repo pair with another (a frontend with its backend)? Name it, or leave it empty.", [[]])


def adapters_for(co: Checkout, app: App) -> list[tuple[str, Evidence]]:
	"""Each built-in adapter that applies to the app, with the dependency or file that makes it apply."""
	out = [(FRAMEWORKS[d.name][1], d.evidence) for d in app.frameworks if FRAMEWORKS[d.name][1]]
	if "django" in app.deps and "djangorestframework" in app.deps:
		out.append(("django_drf", app.deps["djangorestframework"].evidence))
	if not out and app.specs:
		out.append(("openapi_only", co.ev(app.specs[0], 1, f"OpenAPI file {app.specs[0]}")))
	return out


def languages(co: Checkout, gh: GitHub | None) -> list[Fact]:
	facts = []
	for app in co.apps:
		prefix = f"apps.{app.name}"
		langs = _languages(co, app)
		if langs:
			facts.append(LANGUAGES.found(f"{prefix}.languages", [v for v, _ in langs], [e for _, e in langs]))
		if app.frameworks:
			facts.append(LANGUAGES.found(f"{prefix}.frameworks", [{"name": d.name, "spec": d.spec} for d in app.frameworks], [d.evidence for d in app.frameworks]))
		if not app.role.serves:
			continue
		adapters = adapters_for(co, app)
		if len({a for a, _ in adapters}) == 1:
			facts.append(LANGUAGES.inferred(f"{prefix}.adapters", [adapters[0][0]], [e for _, e in adapters]))
		elif adapters:
			facts.append(LANGUAGES.ask(f"{prefix}.adapters", "Two web frameworks apply. Which one serves this app?", [[a] for a, _ in adapters], [e for _, e in adapters]))
		else:
			names = ", ".join(d.name for d in app.frameworks) or "this stack"
			facts.append(LANGUAGES.ask(f"{prefix}.adapters", f"No adapter reads {names}. List the routes in a manual file?", [["manual"]], [d.evidence for d in app.frameworks]))
		if adapters and (entry := app_entry(co, app, adapters[0][0])):
			facts.append(entry)
	return facts


def _languages(co: Checkout, app: App) -> list[tuple[dict, Evidence]]:
	out = []
	pyproject = app.rel("pyproject.toml")
	if co.exists(pyproject):
		version = co.toml(pyproject).get("project", {}).get("requires-python")
		out.append(({"name": "python", "version": version}, co.ev(pyproject, co.line_of(pyproject, "requires-python") or 1)))
	elif co.exists(app.rel("requirements.txt")):
		out.append(({"name": "python", "version": None}, co.ev(app.rel("requirements.txt"), 1, "requirements.txt is committed")))
	pkg = app.rel("package.json")
	if co.exists(pkg):
		lang = "typescript" if co.exists(app.rel("tsconfig.json")) else "javascript"
		node = (co.json(pkg).get("engines") or {}).get("node")
		line = co.line_of(pkg, '"node"') if node else None
		marker = app.rel("tsconfig.json") if lang == "typescript" else pkg
		out.append(({"name": lang, "node": node}, co.ev(pkg, line) if line else co.ev(marker, 1, f"{marker} is committed")))
	gomod = app.rel("go.mod")
	if co.exists(gomod):
		line = co.line_of(gomod, re.compile(r"^go \d"))
		version = co.lines(gomod)[line - 1].split()[1] if line else None
		out.append(({"name": "go", "version": version}, co.ev(gomod, line or 1)))
	for manifest, lang in (("Gemfile", "ruby"), ("pom.xml", "java"), ("Cargo.toml", "rust")):
		if co.exists(app.rel(manifest)):
			out.append(({"name": lang, "version": None}, co.ev(app.rel(manifest), 1, f"{manifest} is committed")))
	return out


FASTAPI_APP = re.compile(r"^(\w+)\s*(?::\s*\w+\s*)?=\s*FastAPI\(")
MOUNTED = re.compile(r"\.mount\(\s*[^,]+,\s*(\w+)")
SETTINGS_ENV = re.compile(r"""DJANGO_SETTINGS_MODULE["']\s*,\s*["']([\w.]+)["']""")
ROOT_URLCONF = re.compile(r"^ROOT_URLCONF\s*=")


def _module(app: App, rel: str) -> str:
	return Path(app.inner(rel)).with_suffix("").as_posix().replace("/", ".")


def app_entry(co: Checkout, app: App, adapter: str) -> Fact | None:
	field = f"apps.{app.name}.entry"
	if adapter == "fastapi":
		made = list(source(co, FASTAPI_APP, app.dir, {".py"}))
		mounted = {(rel, m[1]) for rel, _, m in source(co, MOUNTED, app.dir, {".py"})}
		options = [(f"{_module(app, rel)}:{m[1]}", co.ev(rel, n)) for rel, n, m in made if (rel, m[1]) not in mounted]
		return LANGUAGES.one(field, Status.inferred, options, "Which FastAPI object is the app? Give it as module:attribute.")
	if adapter == "django_drf":
		manage = app.rel("manage.py")
		if co.exists(manage) and (line := co.line_of(manage, SETTINGS_ENV)):
			return LANGUAGES.found(field, SETTINGS_ENV.search(co.lines(manage)[line - 1])[1], [co.ev(manage, line)])
		options = [(_module(app, rel), co.ev(rel, n)) for rel, n, _ in source(co, ROOT_URLCONF, app.dir, {".py"})]
		return LANGUAGES.one(field, Status.inferred, options, "Which settings module does the app run with?")
	if adapter == "openapi_only":
		options = [(app.inner(s), co.ev(s, 1, f"OpenAPI file {s}")) for s in app.specs]
		return LANGUAGES.one(field, Status.inferred, options, "Which OpenAPI file describes the app?")
	if adapter == "nextjs" and not any(f.startswith((app.rel("app/"), app.rel("src/app/"))) for f in co.files):
		return LANGUAGES.ask(field, "No app/ router folder. Where are the routes? (The pages router needs a manual routes file.)", [], [app.deps["next"].evidence])
	return None
