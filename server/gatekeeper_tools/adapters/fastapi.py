"""The FastAPI adapter: routes come from importing the app in its own Python and walking its routers."""

from pathlib import Path

from gatekeeper_tools.adapters import inapp
from gatekeeper_tools.adapters.base import AppCheckout, Cap, Route

SCRIPT = Path(__file__).with_name("fastapi_routes.py")
OPENAPI = Path(__file__).with_name("fastapi_openapi.py")


class FastApiAdapter:
	id = "fastapi"
	capabilities = frozenset({Cap.routes, Cap.openapi})

	def default_gate_classes(self) -> dict[str, list[str]]:
		return {
			"auth": ["get_current_user", "get_optional_current_user", "*current_user*"],
			"perm": ["*permission*", "*authority*", "require_role*"],
			"plan": ["*_plan*", "*credits*"],
			"feature": ["*_enabled", "*billing_v2*"],
			"staff": ["*super_admin*", "*internal_user*", "get_admin_session"],
		}

	def routes(self, app: AppCheckout) -> list[Route]:
		return [Route(**r) for r in inapp.run_json(app, SCRIPT, app.entry or "main:app", "fastapi route listing")]

	def openapi(self, app: AppCheckout) -> dict:
		return inapp.run_json(app, OPENAPI, app.entry or "main:app", "fastapi OpenAPI export")
