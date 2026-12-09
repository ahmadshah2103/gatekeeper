"""The adapter interface. An adapter knows one framework; the workspace config supplies every workspace fact."""

import re
from enum import StrEnum
from importlib.metadata import entry_points
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, computed_field

from gatekeeper_tools.model import RefusalCode, Refused


class Cap(StrEnum):
	routes = "routes"
	openapi = "openapi"
	build_plan = "build_plan"
	ux_routes = "ux_routes"


class Route(BaseModel):
	method: str
	path: str
	name: str
	file: str
	line: int
	end_line: int
	deps: list[str]
	body_checks: list[str] = []


class UxRoute(BaseModel):
	"""A page a person can open. Dynamic segments are written `{name}`, whatever the framework's syntax; the UX grid fills them."""

	path: str
	file: str

	@computed_field
	@property
	def params(self) -> list[str]:
		return re.findall(r"\{([^{}]+)\}", self.path)


class GatedRoute(Route):
	gates: list[str]


class AppCheckout(BaseModel):
	"""Where an adapter reads an app from: a checkout directory plus the app's config entry."""

	dir: Path
	entry: str | None = None
	env: dict[str, str]
	python: Path | None = None  # an interpreter to import the app with, e.g. the head's venv for a base checkout; default the app's own


class Adapter(Protocol):
	id: str
	capabilities: frozenset[Cap]

	def default_gate_classes(self) -> dict[str, list[str]]: ...
	def routes(self, app: AppCheckout) -> list[Route]: ...


class UxAdapter(Adapter, Protocol):
	"""An adapter that declares Cap.ux_routes."""

	def ux_routes(self, app: AppCheckout) -> list[UxRoute]: ...


class OpenApiAdapter(Adapter, Protocol):
	"""An adapter that declares Cap.openapi: the app's OpenAPI document, read from a checkout without a server."""

	def openapi(self, app: AppCheckout) -> dict: ...


def classify(routes: list[Route], classes: dict[str, list[str]]) -> list[GatedRoute]:
	"""Give each route the gate classes whose dependency names it carries. Names match as globs, ignoring case."""
	patterns = {cls: [re.compile("^" + re.escape(n).replace(r"\*", ".*") + "$", re.IGNORECASE) for n in names] for cls, names in classes.items()}

	def gates_of(route: Route) -> list[str]:
		names = {dep.split(".")[0] for dep in route.deps}
		return sorted(cls for cls, pats in patterns.items() if any(p.match(n) for p in pats for n in names))

	return [GatedRoute(**route.model_dump(), gates=gates_of(route)) for route in routes]


def _builtin() -> dict[str, Adapter]:
	from gatekeeper_tools.adapters.django_drf import DjangoDrfAdapter
	from gatekeeper_tools.adapters.fastapi import FastApiAdapter
	from gatekeeper_tools.adapters.manual import ManualAdapter
	from gatekeeper_tools.adapters.nextjs import NextJsAdapter
	from gatekeeper_tools.adapters.openapi_only import OpenApiOnlyAdapter

	return {a.id: a for a in (FastApiAdapter(), DjangoDrfAdapter(), OpenApiOnlyAdapter(), ManualAdapter(), NextJsAdapter())}


def get(adapter_id: str) -> Adapter:
	adapters = _builtin()
	for ep in entry_points(group="gatekeeper.adapters"):
		if ep.name not in adapters:
			adapters[ep.name] = ep.load()()
	if adapter_id not in adapters:
		raise Refused(RefusalCode.unsupported, f"no adapter {adapter_id!r}. Installed: {sorted(adapters)}")
	return adapters[adapter_id]


def require(adapter: Adapter, cap: Cap) -> None:
	if cap not in adapter.capabilities:
		raise Refused(RefusalCode.unsupported, f"adapter {adapter.id} does not support {cap}. Fall back to openapi_only or manual.")
