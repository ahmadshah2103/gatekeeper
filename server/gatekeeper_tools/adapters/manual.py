"""The manual adapter: routes a person lists in a YAML file in the checkout, named by the app's `entry`.

The same format serves a frontend without an adapter, through `ux.routes_file`:

    routes:                                 # API routes, for the gate check
      - method: POST
        path: /api/reports/export
        deps: [session, paid_plan]          # names the config's gate classes match
        file: src/reports.py                # optional, with line and end_line; else the entry's own lines
        line: 40
    ux_routes:                              # pages, for the UX grid
      - path: /projects/{project_id}
"""

from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import AfterValidator, StringConstraints, model_validator

from gatekeeper_tools.adapters import specfile
from gatekeeper_tools.adapters.base import AppCheckout, Cap, Route, UxRoute
from gatekeeper_tools.config import Strict, _parse


def _inside(file: str) -> str:
	if PurePosixPath(file).is_absolute() or ".." in PurePosixPath(file).parts:
		raise ValueError("must be a path inside the app dir")
	return file


UrlPath = Annotated[str, StringConstraints(pattern=r"^/[^\[\]<>]*$")]
CheckoutFile = Annotated[str, AfterValidator(_inside)]


class ManualRoute(Strict):
	method: Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE"]
	path: UrlPath
	deps: tuple[Annotated[str, StringConstraints(min_length=1)], ...] = ()
	name: str | None = None
	file: CheckoutFile | None = None
	line: int | None = None
	end_line: int | None = None

	@model_validator(mode="after")
	def _file_has_lines(self):
		if (self.file is None) != (self.line is None):
			raise ValueError("file and line come together")
		return self


class ManualUxRoute(Strict):
	path: UrlPath
	file: CheckoutFile | None = None


class RoutesFile(Strict):
	routes: tuple[ManualRoute, ...] = ()
	ux_routes: tuple[ManualUxRoute, ...] = ()


class ManualAdapter:
	id = "manual"
	capabilities = frozenset({Cap.routes, Cap.ux_routes})

	def default_gate_classes(self) -> dict[str, list[str]]:
		return {}

	def _read(self, app: AppCheckout) -> tuple[str, RoutesFile, object]:
		rel, data, root = specfile.open_entry(app, self.id, "the routes file")
		return rel, _parse(RoutesFile, data or {}, rel), root

	def routes(self, app: AppCheckout) -> list[Route]:
		rel, parsed, root = self._read(app)
		out = []
		for i, r in enumerate(parsed.routes):
			if r.file:
				file, line, end = r.file, r.line, r.end_line or r.line
			else:
				file, (line, end) = rel, specfile.lines(*specfile.item(specfile.item(root, "routes")[1], i))
			out.append(Route(method=r.method, path=r.path, name=r.name or f"{r.method} {r.path}", file=file, line=line, end_line=end, deps=list(r.deps)))
		return out

	def ux_routes(self, app: AppCheckout) -> list[UxRoute]:
		rel, parsed, _ = self._read(app)
		return [UxRoute(path=u.path, file=u.file or rel) for u in parsed.ux_routes]
