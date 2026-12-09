"""Run inside the app's own Python, with the app directory as cwd. Prints JSON routes on stdout.

argv[1] is the settings module. Walks the URL resolver for every REST framework view, routers, viewsets and
`@api_view` functions included, even views hidden from the schema. A route's deps are its permission classes by name:
an `@action(permission_classes=...)` over the viewset's, else the view's `permission_classes`, which `@permission_classes`
and DRF's defaults fill. `&` and `|` contribute both sides; `~` contributes nothing. Plain Django views are not listed.
Prints no settings or env values.
"""

import inspect
import json
import logging
import os
import sys

sys.path.insert(0, os.getcwd())
logging.disable(logging.CRITICAL)
os.environ["DJANGO_SETTINGS_MODULE"] = sys.argv[1]

import django

django.setup()

from rest_framework.permissions import OperandHolder, SingleOperandHolder
from rest_framework.schemas.generators import EndpointEnumerator, is_api_view
from rest_framework.views import APIView


class Endpoints(EndpointEnumerator):
	def should_include_endpoint(self, path, callback):
		return is_api_view(callback) and not path.rstrip("/").endswith("{format}")


def names(perm):
	if isinstance(perm, OperandHolder):
		return names(perm.op1_class) + names(perm.op2_class)
	if isinstance(perm, SingleOperandHolder):
		return []
	return [perm.__name__]


def handler(callback, method):
	"""The action name and the function that serves it. `@api_view` keeps the view function in its handler's closure."""
	cls = callback.cls
	action = callback.actions[method.lower()] if hasattr(callback, "actions") else method.lower()
	fn = getattr(cls, action)
	cells = [c.cell_contents for c in fn.__closure__ or ()]
	return action, next((c for c in cells if inspect.isfunction(c) and c.__name__ == cls.__name__), fn)


def location(*objs):
	"""File relative to cwd and line range of the first object defined inside the checkout."""
	for obj in objs:
		try:
			lines, line = inspect.getsourcelines(obj)
			file = os.path.relpath(inspect.getsourcefile(obj), os.getcwd())
		except (OSError, TypeError):
			continue
		if not file.startswith(".."):
			return file, line, line + len(lines) - 1
	return "?", 0, 0


routes = []
for path, method, callback in Endpoints().get_api_endpoints():
	cls = callback.cls
	action, fn = handler(callback, method)
	perms = callback.initkwargs.get("permission_classes", cls.permission_classes)
	file, line, end = location(fn, cls)
	routes.append({
		"method": method, "path": path, "name": f"{cls.__name__}.{action}", "file": file, "line": line, "end_line": end,
		"deps": list(dict.fromkeys(n for p in perms for n in names(p))),
		"body_checks": ["get_permissions"] if cls.get_permissions is not APIView.get_permissions else [],
	})
json.dump(sorted(routes, key=lambda r: (r["path"], r["method"])), sys.stdout)
