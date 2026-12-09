"""A read-only view of one repo checkout: its files, their text with line numbers, and the apps it holds.

Nothing here runs the repo's code, its build or its install. Files are read as text, YAML and TOML.
"""

import json
import os
import re
import subprocess
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

import yaml

from gatekeeper_tools.config import Role
from gatekeeper_tools.scan.facts import Evidence

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", "target", "vendor", ".tox", ".turbo", "coverage"}
NOT_APPS = {"tests", "test", "fixtures", "examples", "docs", "e2e", "scripts", ".github"}
MAX_FILES = 40_000
MAX_BYTES = 512_000
MANIFESTS = ("pyproject.toml", "requirements.txt", "package.json", "go.mod", "Gemfile", "pom.xml", "Cargo.toml")
SPEC_NAMES = re.compile(r"^(openapi|swagger)[\w.-]*\.(ya?ml|json)$", re.IGNORECASE)
TEXT_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".go", ".rb", ".java", ".kt", ".rs", ".prisma", ".sql", ".css", ".scss"}


class Located(str):
	"""A YAML string that remembers the 1-based line its text starts on."""

	line: int = 0


class _Loader(yaml.SafeLoader):
	pass


def _located(loader: _Loader, node: yaml.ScalarNode) -> Located:
	s = Located(loader.construct_scalar(node))
	s.line = node.start_mark.line + 1 + (1 if node.style in ("|", ">") else 0)
	return s


_Loader.add_constructor("tag:yaml.org,2002:str", _located)


# Frameworks by the dependency name that declares them: (role, adapter id or None).
FRAMEWORKS: dict[str, tuple[Role, str | None]] = {
	"fastapi": (Role.backend, "fastapi"),
	"django": (Role.backend, None),
	"flask": (Role.backend, None),
	"starlette": (Role.backend, None),
	"litestar": (Role.backend, None),
	"express": (Role.backend, None),
	"fastify": (Role.backend, None),
	"@nestjs/core": (Role.backend, None),
	"hono": (Role.backend, None),
	"koa": (Role.backend, None),
	"rails": (Role.backend, None),
	"github.com/gin-gonic/gin": (Role.backend, None),
	"github.com/labstack/echo/v4": (Role.backend, None),
	"github.com/go-chi/chi/v5": (Role.backend, None),
	"spring-boot-starter-web": (Role.backend, None),
	"axum": (Role.backend, None),
	"actix-web": (Role.backend, None),
	"next": (Role.frontend, "nextjs"),
	"vite": (Role.frontend, None),
	"nuxt": (Role.frontend, None),
	"@sveltejs/kit": (Role.frontend, None),
	"@angular/core": (Role.frontend, None),
	"react-scripts": (Role.frontend, None),
	"@remix-run/react": (Role.frontend, None),
	"astro": (Role.frontend, None),
}


@dataclass(frozen=True)
class Dep:
	name: str
	spec: str
	evidence: Evidence


@dataclass
class App:
	"""An app the checkout holds: a directory with a manifest that names a web framework, or with an OpenAPI file. In a repo
	with neither, a Python or JS package is a library app, and `package` is the line that makes it one."""

	name: str
	dir: str
	role: Role
	deps: dict[str, Dep]
	manifests: list[str]
	specs: list[str] = field(default_factory=list)
	package: Evidence | None = None

	@property
	def ecosystems(self) -> set[str]:
		kinds = {"pyproject.toml": "python", "requirements.txt": "python", "package.json": "node", "go.mod": "go", "Gemfile": "ruby"}
		return {kinds[Path(m).name] for m in self.manifests if Path(m).name in kinds}

	@property
	def frameworks(self) -> list[Dep]:
		return [d for n, d in self.deps.items() if n in FRAMEWORKS]

	def rel(self, path: str) -> str:
		return path if self.dir == "." else f"{self.dir}/{path}"

	def inner(self, rel: str) -> str:
		"""A repo-relative path, relative to the app dir."""
		return rel if self.dir == "." else rel[len(self.dir) + 1 :]

	def owns(self, path: str) -> bool:
		return self.dir == "." or path == self.dir or path.startswith(self.dir + "/")


class Checkout:
	def __init__(self, root: Path, slug: str):
		self.root = root.resolve()
		self.slug = slug
		self._texts: dict[str, str | None] = {}  # per scan: a later scan in the same server must see edited files

	@cached_property
	def files(self) -> list[str]:
		"""Files git would commit: tracked ones plus untracked ones .gitignore does not exclude. A folder that is not the
		top of a git checkout is walked instead, skipping dependency and build folders."""
		top = _git(self.root, "rev-parse", "--show-toplevel")
		if top and Path(top.strip()).resolve() == self.root:
			listed = _git(self.root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
			if listed is not None:
				names = {n for n in listed.split("\0") if n and (self.root / n).is_file()}
				return sorted(n for n in names if not SKIP_DIRS & set(Path(n).parts[:-1]))[:MAX_FILES]
		out: list[str] = []
		for dirpath, dirnames, filenames in os.walk(self.root):
			dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
			rel = Path(dirpath).relative_to(self.root)
			out += [(rel / f).as_posix() for f in filenames]
			if len(out) > MAX_FILES:
				break
		return sorted(out)

	def exists(self, rel: str) -> bool:
		return (self.root / rel).is_file()

	def text(self, rel: str) -> str | None:
		if rel not in self._texts:
			self._texts[rel] = _read(self.root / rel)
		return self._texts[rel]

	def lines(self, rel: str) -> list[str]:
		return (self.text(rel) or "").splitlines()

	def ev(self, rel: str, line: int, text: str | None = None) -> Evidence:
		if text is None:
			lines = self.lines(rel)
			text = lines[line - 1].strip() if 0 < line <= len(lines) else rel
		return Evidence(file=rel, line=line, text=text[:200])

	def line_of(self, rel: str, pattern: str | re.Pattern) -> int | None:
		pat = pattern if isinstance(pattern, re.Pattern) else re.compile(re.escape(pattern))
		return next((n for n, ln in enumerate(self.lines(rel), 1) if pat.search(ln)), None)

	def grep(self, pattern: re.Pattern, under: str = ".", suffixes: set[str] | None = None) -> Iterator[tuple[str, int, re.Match]]:
		"""(file, line, match) for every match in each text file under `under`. `^` and `$` anchor at lines, and a
		match may span lines (a decorator split over two), so its line is where its first visible character is."""
		suffixes = suffixes or TEXT_SUFFIXES
		prefix = "" if under == "." else under.rstrip("/") + "/"
		multiline = re.compile(pattern.pattern, pattern.flags | re.MULTILINE)
		for rel in self.files:
			if rel.startswith(prefix) and Path(rel).suffix in suffixes and (text := self.text(rel)):
				for m in multiline.finditer(text):
					start = m.start() + len(m[0]) - len(m[0].lstrip())
					yield rel, text.count("\n", 0, start) + 1, m

	def yaml(self, rel: str):
		"""The file's data with every string a `Located`, or None when it does not parse."""
		try:
			return yaml.load(self.text(rel) or "", Loader=_Loader)
		except yaml.YAMLError:
			return None

	def toml(self, rel: str) -> dict:
		try:
			return tomllib.loads(self.text(rel) or "")
		except tomllib.TOMLDecodeError:
			return {}

	def json(self, rel: str) -> dict:
		try:
			data = json.loads(self.text(rel) or "{}")
		except json.JSONDecodeError:
			return {}
		return data if isinstance(data, dict) else {}

	def workflows(self) -> list[tuple[str, dict]]:
		out = []
		for rel in self.files:
			if rel.startswith(".github/workflows/") and rel.endswith((".yml", ".yaml")) and isinstance(data := self.yaml(rel), dict):
				out.append((rel, data))
		return out

	@cached_property
	def apps(self) -> list[App]:
		return _detect_apps(self)


def _git(root: Path, *args: str) -> str | None:
	"""A read-only git query, or None when git fails."""
	try:
		proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=60, check=False)
	except (OSError, subprocess.TimeoutExpired):
		return None
	return proc.stdout if proc.returncode == 0 else None


def _read(path: Path) -> str | None:
	try:
		if path.stat().st_size > MAX_BYTES:
			return None
		return path.read_text(errors="replace")
	except OSError:
		return None


def _dep_name(spec: str) -> str:
	m = re.match(r"\s*([A-Za-z0-9_.@/-]+)", spec)
	return m[1].lower().replace("_", "-") if m else ""


def _deps(co: Checkout, rel: str) -> list[Dep]:
	"""Runtime dependencies a manifest declares, each with the line that declares it."""
	name = Path(rel).name
	found: list[tuple[str, str]] = []
	if name == "pyproject.toml":
		data = co.toml(rel)
		found = [(_dep_name(s), s) for s in data.get("project", {}).get("dependencies", [])]
		found += [(_dep_name(k), f"{k} {v}") for k, v in data.get("tool", {}).get("poetry", {}).get("dependencies", {}).items()]
	elif name == "requirements.txt":
		found = [(_dep_name(ln), ln.strip()) for ln in co.lines(rel) if ln.strip() and not ln.lstrip().startswith(("#", "-"))]
	elif name == "package.json":
		data = co.json(rel)
		found = [(k.lower(), f"{k} {v}") for key in ("dependencies", "devDependencies") for k, v in (data.get(key) or {}).items()]
	elif name == "go.mod":
		found = [(m[1].lower(), m[0].strip()) for ln in co.lines(rel) if (m := re.match(r"^\s*(?:require\s+)?([\w.-]+\.\w+/[\w./-]+)\s+v[\w.+-]+", ln))]
	elif name == "Gemfile":
		found = [(m[1].lower(), ln.strip()) for ln in co.lines(rel) if (m := re.match(r"""^\s*gem\s+["']([\w-]+)["']""", ln))]
	elif name == "pom.xml":
		found = [(m[1].lower(), m[0]) for m in re.finditer(r"<artifactId>([\w.-]+)</artifactId>", co.text(rel) or "")]
	elif name == "Cargo.toml":
		found = [(k.lower(), f"{k} {v}") for k, v in co.toml(rel).get("dependencies", {}).items()]
	out = []
	for dep, spec in found:
		if dep:
			out.append(Dep(dep, spec, co.ev(rel, co.line_of(rel, _declares(name, dep)) or 1)))
	return out


def _declares(manifest: str, dep: str) -> re.Pattern:
	"""The line that declares `dep` in a manifest: a JSON key, a TOML key, or a requirement string."""
	name = re.escape(dep)
	if manifest == "package.json":
		return re.compile(rf'^\s*"{name}"\s*:', re.IGNORECASE)
	if manifest == "Cargo.toml":
		return re.compile(rf"^\s*{name}\s*=", re.IGNORECASE)
	return re.compile(rf"""(^|["'\s<]){name}($|["'\s<>=!~\[;@^])""", re.IGNORECASE)


def _is_spec(co: Checkout, rel: str) -> bool:
	if not SPEC_NAMES.match(Path(rel).name):
		return False
	head = "\n".join(co.lines(rel)[:40])
	return bool(re.search(r"""^\s*["']?(openapi|swagger)["']?\s*:""", head, re.MULTILINE))


# What makes a manifest's folder a package, strongest first: a command it installs, then its name or entry point.
PACKAGE_KEYS = {
	"pyproject.toml": (("project", "scripts"), ("tool", "poetry", "scripts"), ("project", "name"), ("tool", "poetry", "name")),
	"package.json": (("bin",), ("main",), ("exports",), ("module",)),
}


def _package(co: Checkout, manifests: list[str]) -> Evidence | None:
	"""The line that makes a folder a Python or JS package, or None when no manifest declares one."""
	for rel in manifests:
		kind = Path(rel).name
		data = co.toml(rel) if kind == "pyproject.toml" else co.json(rel) if kind == "package.json" else {}
		for keys in PACKAGE_KEYS.get(kind, ()):
			node = data
			for key in keys:
				node = node.get(key) if isinstance(node, dict) else None
			if not node:
				continue
			if kind == "package.json":
				line = co.line_of(rel, re.compile(rf'^\s*"{keys[0]}"\s*:'))
			elif keys[-1] == "scripts":
				line = co.line_of(rel, re.compile(rf"^\s*\[{re.escape('.'.join(keys))}\]"))
			else:
				line = co.line_of(rel, re.compile(r"^\s*name\s*="))
			return co.ev(rel, line or 1)
	return None


def _app_name(role: Role, rel_dir: str, roles: list[Role]) -> str:
	if roles.count(role) == 1 or rel_dir == ".":
		return role.value
	base = re.sub(r"[^a-z0-9_-]+", "-", Path(rel_dir).name.lower()).strip("-")
	return (base if base[:1].isalpha() else f"app-{base}")[:24]


def _detect_apps(co: Checkout) -> list[App]:
	"""A folder up to two deep whose manifests name a web framework is an app. An OpenAPI file joins the app whose
	folder holds it, and makes a backend app of its own folder when no app does. A repo with no app so far holds a
	library app in each folder whose manifest describes a Python or JS package."""
	manifests: dict[str, list[str]] = {}
	specs: list[str] = []
	for rel in co.files:
		parts = Path(rel).parts
		if len(parts) > 4 or {"tests", "test", "fixtures", "examples", "node_modules"} & set(parts[:-1]):
			continue
		if Path(rel).name in MANIFESTS and len(parts) <= 3 and not NOT_APPS & set(parts[:-1]):
			manifests.setdefault(Path(rel).parent.as_posix(), []).append(rel)
		elif _is_spec(co, rel):
			specs.append(rel)
	apps: list[App] = []
	for d, files in sorted(manifests.items()):
		deps = {dep.name: dep for m in files for dep in _deps(co, m)}
		roles = {FRAMEWORKS[n][0] for n in deps if n in FRAMEWORKS}
		if roles:
			role = Role.frontend if Role.frontend in roles else Role.backend
			apps.append(App(name="", dir=d, role=role, deps=deps, manifests=files))
	for spec in specs:
		owners = [a for a in apps if a.owns(spec)]
		if owners:
			max(owners, key=lambda a: len(a.dir)).specs.append(spec)
		else:
			apps.append(App(name="", dir=Path(spec).parent.as_posix(), role=Role.backend, deps={}, manifests=[], specs=[spec]))
	if not apps:
		for d, files in sorted(manifests.items()):
			if package := _package(co, files):
				apps.append(App(name="", dir=d, role=Role.library, deps={dep.name: dep for m in files for dep in _deps(co, m)}, manifests=files, package=package))
	roles = [a.role for a in apps]
	names: list[str] = []
	for app in apps:
		name = _app_name(app.role, app.dir, roles)
		app.name = name if name not in names else f"{name[:21]}-{len(names)}"
		names.append(app.name)
	return apps


TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|fixtures|e2e|spec)/|(^|/)test_[^/]*\.py$|_test\.(py|go)$|\.(test|spec)\.[jt]sx?$")


def is_test(rel: str) -> bool:
	return bool(TEST_PATH.search(rel))


def source(co: Checkout, pattern: re.Pattern, under: str = ".", suffixes: set[str] | None = None) -> Iterator[tuple[str, int, re.Match]]:
	"""`grep` over files that are not tests or fixtures."""
	return ((rel, n, m) for rel, n, m in co.grep(pattern, under, suffixes) if not is_test(rel))


def runner_prefix(co: Checkout, app: App) -> tuple[str, Evidence] | None:
	"""How a Python app's commands run: `uv run ` or `poetry run `, from the committed lockfile."""
	for where in dict.fromkeys([app.dir, "."]):
		for lock, prefix in (("uv.lock", "uv run "), ("poetry.lock", "poetry run ")):
			rel = lock if where == "." else f"{where}/{lock}"
			if co.exists(rel):
				return prefix, co.ev(rel, 1, f"{lock} is committed")
	return None


def env_examples(co: Checkout, app: App) -> list[str]:
	"""Committed example env files of an app: `.env.example`, `.env.sample`, `.env.template` and the like."""
	pattern = re.compile(r"^\.env\.(example|sample|template|dist|defaults)$|^example\.env$")
	return [rel for rel in co.files if Path(rel).parent.as_posix() == app.dir and pattern.match(Path(rel).name)]


def package_manager(co: Checkout, app: App) -> tuple[str, Evidence] | None:
	"""The Node package manager: the `packageManager` field, else the lockfile in the app dir or the repo root."""
	pkg = app.rel("package.json")
	if co.exists(pkg) and (pm := co.json(pkg).get("packageManager")):
		return pm.split("@")[0], co.ev(pkg, co.line_of(pkg, '"packageManager"') or 1)
	locks = {"pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn", "package-lock.json": "npm", "bun.lockb": "bun", "bun.lock": "bun"}
	for where in dict.fromkeys([app.dir, "."]):
		for lock, pm in locks.items():
			rel = lock if where == "." else f"{where}/{lock}"
			if co.exists(rel):
				return pm, co.ev(rel, 1, f"{lock} is committed")
	return None
