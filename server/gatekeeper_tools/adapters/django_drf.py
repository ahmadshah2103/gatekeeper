"""The django_drf adapter: routes come from Django's URL resolver, run in the app's own Python with its settings module.

`entry` is the settings module, else the app env's DJANGO_SETTINGS_MODULE. A view that overrides get_permissions() shows
its `permission_classes` as deps and `get_permissions` in body_checks, since only a request decides what it returns.
"""

from pathlib import Path

from gatekeeper_tools.adapters import inapp
from gatekeeper_tools.adapters.base import AppCheckout, Cap, Route
from gatekeeper_tools.model import RefusalCode, Refused

SCRIPT = Path(__file__).with_name("django_drf_routes.py")


class DjangoDrfAdapter:
	id = "django_drf"
	capabilities = frozenset({Cap.routes})

	def default_gate_classes(self) -> dict[str, list[str]]:
		return {
			"auth": ["*Authenticated*"],
			"perm": ["*Permission*"],
			"plan": ["*Plan*", "*Subscription*", "*Credits*"],
			"feature": ["*Feature*", "*Enabled"],
			"staff": ["IsAdminUser", "*Staff*", "*Superuser*"],
		}

	def routes(self, app: AppCheckout) -> list[Route]:
		settings_module = app.entry or app.env.get("DJANGO_SETTINGS_MODULE")
		if not settings_module:
			raise Refused(RefusalCode.not_configured, f"django_drf needs entry: the settings module of the app in {app.dir}")
		return [Route(**r) for r in inapp.run_json(app, SCRIPT, settings_module, "django_drf route listing")]
