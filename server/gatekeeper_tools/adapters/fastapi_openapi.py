"""Run inside the app's own Python, with the app directory as cwd. Prints the app's OpenAPI document as JSON on stdout.

argv[1] is the import string, `module:attribute`. Mounted FastAPI sub-applications are merged in under their mount path,
with their component schemas. Prints no settings or env values.
"""

import importlib
import json
import logging
import os
import sys

sys.path.insert(0, os.getcwd())
logging.disable(logging.CRITICAL)

from fastapi import FastAPI
from starlette.routing import Mount


def merge(app, prefix, doc):
	for route in app.routes:
		if isinstance(route, Mount) and isinstance(route.app, FastAPI):
			sub = route.app.openapi()
			doc["paths"].update({prefix + route.path + path: item for path, item in sub.get("paths", {}).items()})
			doc.setdefault("components", {}).setdefault("schemas", {}).update(sub.get("components", {}).get("schemas", {}))
			merge(route.app, prefix + route.path, doc)


module, _, attr = sys.argv[1].partition(":")
target = getattr(importlib.import_module(module), attr or "app")
app = target() if callable(target) and not isinstance(target, FastAPI) else target
doc = app.openapi()
doc.setdefault("paths", {})
merge(app, "", doc)
json.dump(doc, sys.stdout)
