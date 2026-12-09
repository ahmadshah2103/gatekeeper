"""The contract every adapter must pass. An adapter's own tests call check() on a small app and assert it returns no problems."""

import re
from collections import Counter

from gatekeeper_tools.adapters.base import Adapter, AppCheckout, Cap, Route, UxRoute

METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE"}
ADAPTER_ID = re.compile(r"^[a-z][a-z0-9_-]*$")
UNKNOWN_FILE = "?"


def check(adapter: Adapter, app: AppCheckout) -> list[str]:
	problems = []
	if not ADAPTER_ID.match(adapter.id):
		problems.append(f"id {adapter.id!r} is not lower-case kebab or snake")
	problems += [f"unknown capability {c!r}" for c in adapter.capabilities if c not in set(Cap)]
	for cls, names in adapter.default_gate_classes().items():
		if not names or not all(isinstance(n, str) and n for n in names):
			problems.append(f"gate class {cls!r} needs one or more non-empty names")
	if Cap.routes in adapter.capabilities:
		first = adapter.routes(app)
		if not first:
			problems.append("routes() found no routes in the contract app")
		problems += [p for route in first for p in _route_problems(route, app)]
		if [r.model_dump() for r in adapter.routes(app)] != [r.model_dump() for r in first]:
			problems.append("routes() gave a different answer on a second call")
	if Cap.ux_routes in adapter.capabilities:
		first_ux = adapter.ux_routes(app)
		if not first_ux:
			problems.append("ux_routes() found no pages in the contract app")
		problems += [p for ux in first_ux for p in _ux_problems(ux, app)]
		problems += [f"{path}: listed twice" for path, n in Counter(ux.path for ux in first_ux).items() if n > 1]
		if [u.model_dump() for u in adapter.ux_routes(app)] != [u.model_dump() for u in first_ux]:
			problems.append("ux_routes() gave a different answer on a second call")
	if Cap.openapi in adapter.capabilities:
		doc = adapter.openapi(app)
		if not isinstance(doc, dict) or not isinstance(doc.get("paths"), dict) or not doc["paths"]:
			problems.append("openapi() gave no document with paths for the contract app")
	return problems


def _route_problems(route: Route, app: AppCheckout) -> list[str]:
	where = f"{route.method} {route.path}"
	problems = []
	if route.method not in METHODS:
		problems.append(f"{where}: method is not an upper-case HTTP method")
	if not route.path.startswith("/"):
		problems.append(f"{where}: path does not start with /")
	if not all(route.deps):
		problems.append(f"{where}: empty dependency name")
	if route.file == UNKNOWN_FILE:
		if route.line or route.end_line:
			problems.append(f"{where}: unknown file with a line number")
	elif bad := _file_problem(route.file, app):
		problems.append(f"{where}: {bad}")
	elif not 1 <= route.line <= route.end_line:
		problems.append(f"{where}: lines {route.line}..{route.end_line} are not a range")
	return problems


def _ux_problems(ux: UxRoute, app: AppCheckout) -> list[str]:
	problems = []
	if not ux.path.startswith("/"):
		problems.append(f"{ux.path}: path does not start with /")
	if re.search(r"[\[\]<>]", ux.path):
		problems.append(f"{ux.path}: path keeps framework parameter syntax; write {{name}}")
	if len(set(ux.params)) != len(ux.params):
		problems.append(f"{ux.path}: a parameter name repeats")
	if ux.file != UNKNOWN_FILE and (bad := _file_problem(ux.file, app)):
		problems.append(f"{ux.path}: {bad}")
	return problems


def _file_problem(file: str, app: AppCheckout) -> str | None:
	if file.startswith("/") or not (app.dir / file).resolve().is_relative_to(app.dir.resolve()):
		return f"file {file} is not a path inside the checkout"
	if not (app.dir / file).is_file():
		return f"file {file} does not exist"
	return None
