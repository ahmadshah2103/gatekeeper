"""Run inside the app's own Python, with the app directory as cwd. Prints JSON routes on stdout.

argv[1] is the import string, `module:attribute`. Walks every APIRoute through include_router and mounted
sub-applications, with each route's resolved dependency tree. Prints no settings or env values.
"""

import importlib
import inspect
import json
import logging
import os
import re
import sys

sys.path.insert(0, os.getcwd())
logging.disable(logging.CRITICAL)

from fastapi import FastAPI
from fastapi.routing import APIRoute
from starlette.routing import Mount

BODY = re.compile(r"\bawait\s+((?:require|ensure|check|assert)_\w+|\w*permission\w*)\s*\(")


def flatten(routes):
	"""APIRoutes with their effective dependencies. FastAPI >= 0.140 keeps included routers lazy."""
	try:
		from fastapi.routing import iter_route_contexts
	except ImportError:
		yield from (r for r in routes if isinstance(r, APIRoute))
		return
	for rc in iter_route_contexts(routes):
		eff = rc._route_context
		if eff is not None and isinstance(rc.original_route, APIRoute) and eff.dependant is not None:
			yield eff
		elif eff is None and isinstance(rc.route, APIRoute):
			yield rc.route


def deps_of(dependant, seen, out):
	for d in dependant.dependencies:
		call = d.call
		qual = getattr(call, "__qualname__", getattr(call, "__name__", repr(call)))
		key = (getattr(call, "__module__", ""), qual)
		if key in seen:
			continue
		seen.add(key)
		out.append(qual)
		deps_of(d, seen, out)


def walk(app, prefix, out):
	for route in flatten(app.routes):
		deps: list[str] = []
		deps_of(route.dependant, set(), deps)
		try:
			lines, line = inspect.getsourcelines(route.endpoint)
			file = os.path.relpath(inspect.getsourcefile(route.endpoint), os.getcwd())
			body = sorted(set(BODY.findall("".join(lines))))
			end = line + len(lines) - 1
		except (OSError, TypeError):
			file, line, end, body = "?", 0, 0, []
		for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
			out.append({"method": method, "path": prefix + route.path, "name": route.name, "file": file,
						"line": line, "end_line": end, "deps": deps, "body_checks": body})
	for route in app.routes:
		if isinstance(route, Mount) and isinstance(route.app, FastAPI):
			walk(route.app, prefix + route.path, out)


module, _, attr = sys.argv[1].partition(":")
target = getattr(importlib.import_module(module), attr or "app")
app = target() if callable(target) and not isinstance(target, FastAPI) else target
routes: list[dict] = []
walk(app, "", routes)
json.dump(sorted(routes, key=lambda r: (r["path"], r["method"])), sys.stdout)
