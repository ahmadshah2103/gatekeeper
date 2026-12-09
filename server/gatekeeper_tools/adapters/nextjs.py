"""The nextjs adapter: file-system routes under the app router, read from the checkout with no Node install.

`page.*` files are UX routes; `route.*` handlers are API routes. The app router lives in `app/` or `src/app/`, or where
`entry` says. Route groups `(name)` leave the URL; private `_folders`, parallel `@slots` and intercepting `(.)` folders
add no URL of their own and are skipped. `[id]`, `[...slug]` and `[[...slug]]` become `{id}` and `{slug}`.

A handler's deps are the wrapper it is exported through (`export const GET = withAuth(...)`) and the functions it awaits
by bare name (`await auth()`), read from its export line up to the next export. That is a text read, not a parse.
"""

import re
from itertools import pairwise
from pathlib import Path

from gatekeeper_tools.adapters.base import AppCheckout, Cap, Route, UxRoute
from gatekeeper_tools.model import RefusalCode, Refused

PAGE = {"page.tsx", "page.ts", "page.jsx", "page.js", "page.mdx"}
HANDLER = {"route.tsx", "route.ts", "route.jsx", "route.js"}
VERBS = "GET|HEAD|POST|PUT|DELETE|PATCH|OPTIONS"
EXPORT = re.compile(rf"^export\s+(?:async\s+)?function\s+({VERBS})\b|^export\s+const\s+({VERBS})\s*=\s*(?:(\w+)\s*\()?")
REEXPORT = re.compile(r"^export\s*\{([^}]*)\}")
AWAITED = re.compile(r"\bawait\s+(\w+)\s*\(")


def _url(rel_dir: Path) -> str | None:
	"""The URL of a route folder, or None when a segment keeps it out of routing."""
	parts = []
	for seg in rel_dir.parts:
		if seg.startswith(("_", "@", "(.)", "(..)", "(...)")):
			return None
		if seg.startswith("(") and seg.endswith(")"):
			continue
		parts.append(re.sub(r"^\[{1,2}(?:\.\.\.)?([^\]]+)\]{1,2}$", r"{\1}", seg))
	return "/" + "/".join(parts)


def _handlers(text: str) -> list[tuple[str, int, int, list[str]]]:
	"""(method, first line, last line, deps) for each HTTP method a route file exports."""
	lines = text.splitlines()
	starts = [i for i, ln in enumerate(lines) if ln.startswith("export")] + [len(lines)]
	out = []
	for start, nxt in pairwise(starts):
		end = max(i for i in range(start, nxt) if lines[i].strip() or i == start)
		body = "\n".join(lines[start : end + 1])
		if m := EXPORT.match(lines[start]):
			wrapper = [m[3]] if m[3] and m[3] != "async" else []
			deps = list(dict.fromkeys(wrapper + AWAITED.findall(body)))
			out.append((m[1] or m[2], start + 1, end + 1, deps))
		elif m := REEXPORT.match(lines[start]):
			for name in m[1].split(","):
				verb = name.split(" as ")[-1].strip()
				if re.fullmatch(VERBS, verb):
					out.append((verb, start + 1, start + 1, []))
	return out


class NextJsAdapter:
	id = "nextjs"
	capabilities = frozenset({Cap.routes, Cap.ux_routes})

	def default_gate_classes(self) -> dict[str, list[str]]:
		return {
			"auth": ["auth", "getServerSession", "getSession", "currentUser", "*requireUser*", "*requireAuth*", "withAuth*"],
			"perm": ["*permission*", "*requireRole*", "withRole*"],
			"plan": ["*plan*", "*subscription*", "*credits*"],
		}

	def _root(self, app: AppCheckout) -> Path:
		if app.entry and not (app.dir / app.entry).resolve().is_relative_to(app.dir.resolve()):
			raise Refused(RefusalCode.bad_config, f"nextjs entry {app.entry} is outside the app dir {app.dir}")
		for rel in [app.entry] if app.entry else ["app", "src/app"]:
			if (app.dir / rel).is_dir():
				return app.dir / rel
		if any((app.dir / p).is_dir() for p in ("pages", "src/pages")):
			raise Refused(RefusalCode.unsupported, f"{app.dir} uses the pages router, which nextjs does not read yet. List its pages in a manual routes file.")
		raise Refused(RefusalCode.not_found, f"no app router directory in {app.dir} (looked for {app.entry or 'app, src/app'})")

	def _files(self, app: AppCheckout, names: set[str]) -> list[tuple[str, str]]:
		"""(url, file relative to the app dir) for each routable file with one of these names."""
		root = self._root(app)
		found = []
		for path in sorted(root.rglob("*")):
			url = _url(path.parent.relative_to(root)) if path.name in names and path.is_file() else None
			if url is not None:
				found.append((url, path.relative_to(app.dir).as_posix()))
		return found

	def ux_routes(self, app: AppCheckout) -> list[UxRoute]:
		return sorted((UxRoute(path=url, file=file) for url, file in self._files(app, PAGE)), key=lambda u: u.path)

	def routes(self, app: AppCheckout) -> list[Route]:
		out = [
			Route(method=method, path=url, name=method, file=file, line=line, end_line=end, deps=deps)
			for url, file in self._files(app, HANDLER)
			for method, line, end, deps in _handlers((app.dir / file).read_text())
		]
		return sorted(out, key=lambda r: (r.path, r.method))
