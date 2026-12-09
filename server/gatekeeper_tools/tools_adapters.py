"""Tools that read an app through its framework adapter."""

import hashlib
import json
from collections import Counter
from pathlib import Path

from gatekeeper_tools import artifacts, procenv, settings
from gatekeeper_tools.adapters import base
from gatekeeper_tools.app import mcp, refusing
from gatekeeper_tools.config import load_workspace
from gatekeeper_tools.model import RefusalCode, Refused, ToolResult


@mcp.tool()
@refusing
def list_routes(workspace: str, repo: str, app: str, checkout: str) -> ToolResult:
	"""List an app's routes with their gate classes, read from a checkout of the repo. Full list goes to a file."""
	ws = load_workspace(workspace)
	profile = ws.repo(repo)
	if app not in profile.config.apps:
		raise Refused(RefusalCode.not_configured, f"{repo} has no app {app!r}. Apps: {sorted(profile.config.apps)}")
	app_cfg = profile.config.apps[app]
	root = Path(checkout)
	if not (root / ".git").exists():
		raise Refused(RefusalCode.bad_input, f"{checkout} is not a git checkout")
	adapter = next((base.get(a) for a in app_cfg.adapters if base.Cap.routes in base.get(a).capabilities), None)
	if adapter is None:
		raise Refused(RefusalCode.unsupported, f"no adapter of {app_cfg.adapters} lists routes. Fall back to openapi_only or manual.")
	classes = app_cfg.gates.classes if app_cfg.gates else adapter.default_gate_classes()
	env = procenv.build(ws, profile, app, procenv.static_ctx(profile, root, app), strict=False)
	routes = base.classify(adapter.routes(base.AppCheckout(dir=root / app_cfg.dir, entry=app_cfg.entry, env=env)), classes)
	key = hashlib.sha256(f"{repo}:{app}:{root.resolve()}".encode()).hexdigest()[:12]
	art = artifacts.write(settings.home() / "artifacts" / f"routes-{key}.json", json.dumps([r.model_dump() for r in routes], indent=1), [])
	sets = Counter("+".join(r.gates) or "none" for r in routes)
	return ToolResult(
		ok=True,
		summary=f"{len(routes)} operations via {adapter.id}",
		data={"adapter": adapter.id, "classes_from": "config" if app_cfg.gates else "adapter defaults", "gate_sets": dict(sets.most_common())},
		artifacts=[art],
	)
