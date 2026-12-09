"""Auth and login, roles, and plan gates for each backend app (and a Next.js frontend, which serves its own routes).

Everything here is inferred at best: auth code, role enums and dependency names suggest a value, and a person
confirms it. The free actor, the other tenant and the gate control request are always asked, since a wrong guess
there removes the check that catches an ungated paid route.
"""

import re

from gatekeeper_tools.adapters import base
from gatekeeper_tools.adapters.base import AppCheckout
from gatekeeper_tools.config import Role
from gatekeeper_tools.github import GitHub
from gatekeeper_tools.model import Refused
from gatekeeper_tools.scan.checkout import App, Checkout, env_examples, source
from gatekeeper_tools.scan.facts import Evidence, Fact, Scanner, Status
from gatekeeper_tools.scan.stack import adapters_for, app_entry

AUTH = Scanner("auth")
ROLES = Scanner("roles")
GATES = Scanner("gates")

KIND_SIGNS = {
	"bearer": re.compile(r"\bOAuth2PasswordBearer\b|\bHTTPBearer\b|\bJWTAuthentication\b|\bTokenAuthentication\b|[\"']Bearer [\"'{$]"),
	"session_cookie": re.compile(r"\bSessionMiddleware\b|\bSessionAuthentication\b|\.set_cookie\(|cookies\(\)\.set\(|\bexpress-session\b|\biron-session\b"),
}
SESSION_DEPS = {"next-auth", "@auth/core", "iron-session", "express-session", "@supabase/ssr"}
LOGIN_WORDS = r"(?:login|log-in|signin|sign-in|sign_in|token|sessions?)"
LOGIN_ROUTE = re.compile(rf"""\.(?:post|route|api_route)\(\s*["']([^"']*/{LOGIN_WORDS}/?)["']""")
DJANGO_LOGIN = re.compile(rf"""\bpath\(\s*["']([^"']*{LOGIN_WORDS}/?)["']""")
ROUTER_PREFIX = re.compile(r"""APIRouter\([^)]*prefix\s*=\s*["']([^"']+)["']""")
FORM_LOGIN = re.compile(r"\bOAuth2PasswordRequestForm\b")
ACCESS_TOKEN = re.compile(r"""["']access_token["']""")

PY_ROLE_ENUM = re.compile(r"^class\s+(\w*Roles?)\((?:str,\s*)?(?:enum\.|models\.)?(?:Str|Int)?(?:Enum|TextChoices|IntegerChoices)\)")
TS_ROLE_ENUM = re.compile(r"^(?:export\s+)?enum\s+(\w*Roles?)\s*\{")
TS_ROLE_UNION = re.compile(r"""^(?:export\s+)?type\s+(\w*Roles?)\s*=\s*((?:\s*\|?\s*["'][\w-]+["'])+)\s*;?\s*$""")
TENANT_MODEL = re.compile(r"^(?:class|model|export\s+(?:class|interface|type))\s+(Organi[sz]ation|Org|Workspace|Team|Tenant|Company)\b")
FLAG_KEY = re.compile(r"^\s*([A-Z0-9_]*(?:GATE|PLAN|BILLING|PAYWALL|ENTITLEMENT|SUBSCRIPTION)[A-Z0-9_]*_ENABLED|ENABLE_[A-Z0-9_]*(?:GATE|PLAN|BILLING)[A-Z0-9_]*)\s*=")

DEP_USES = [
	re.compile(r"\b(?:Depends|Security)\(\s*([A-Za-z_][\w.]*)"),
	re.compile(r"\bpermission_classes\s*=\s*[\[(]([^\])]*)"),
	re.compile(r"@permission_classes\(\s*[\[(]([^\])]*)"),
	re.compile(r"^\s*@(login_required|permission_required|staff_member_required|\w*require\w*)\b"),
]
GENERIC_CLASSES = {
	"auth": ["*current_user*", "*authenticated*", "login_required", "auth", "*require_user*", "*requireuser*", "*requireauth*", "withauth*", "*session*"],
	"perm": ["*permission*", "*require_role*", "*requirerole*", "withrole*"],
	"plan": ["*plan*", "*subscription*", "*entitlement*", "*credits*", "*paid*", "*billing*"],
	"feature": ["*feature*", "*_enabled"],
	"staff": ["*staff*", "*superuser*", "*super_admin*", "isadminuser"],
}


def _targets(co: Checkout) -> list[App]:
	return [a for a in co.apps if a.role is Role.backend or "next" in a.deps]


def auth(co: Checkout, gh: GitHub | None) -> list[Fact]:
	facts = []
	for app in _targets(co):
		prefix = f"apps.{app.name}.auth"
		kinds = _kind_signs(co, app)
		if kinds:
			kind = AUTH.one(f"{prefix}.kind", Status.inferred, kinds, "The code shows both session cookies and bearer tokens. Which do clients log in with?")
		else:
			kind = AUTH.ask(f"{prefix}.kind", "No auth code found. Do clients log in with a session cookie or a bearer token, or is there no login?", ["session_cookie", "bearer", "none"])
		facts.append(kind)
		if logins := _login_paths(co, app):
			facts.append(AUTH.one(f"{prefix}.login.path", Status.inferred, logins, "Several routes look like a login. Which one logs an actor in?"))
		else:
			facts.append(AUTH.ask(f"{prefix}.login.path", "No login route found. Which request logs an actor in, or does sign-in go through SSO only?"))
		if form := next(source(co, FORM_LOGIN, app.dir, {".py"}), None):
			ev = co.ev(form[0], form[1])
			facts += [AUTH.inferred(f"{prefix}.login.body", "form", [ev]), AUTH.inferred(f"{prefix}.login.user_field", "username", [ev])]
		if kind.value == "bearer":
			hit = next(source(co, ACCESS_TOKEN, app.dir), None)
			if hit:
				facts.append(AUTH.inferred(f"{prefix}.token_from", "json:access_token", [co.ev(hit[0], hit[1])]))
			else:
				facts.append(AUTH.ask(f"{prefix}.token_from", "Where does the login answer carry the token: cookie:<name> or json:<path>?"))
	return facts


def _kind_signs(co: Checkout, app: App) -> list[tuple[str, Evidence]]:
	out = [(kind, co.ev(rel, n)) for kind, pat in KIND_SIGNS.items() for rel, n, _ in source(co, pat, app.dir)]
	out += [("session_cookie", app.deps[d].evidence) for d in SESSION_DEPS if d in app.deps]
	for spec in app.specs:
		doc = co.yaml(spec)
		schemes = ((doc or {}).get("components") or {}).get("securitySchemes") or {} if isinstance(doc, dict) else {}
		for name, scheme in schemes.items():
			if not isinstance(scheme, dict):
				continue
			kind = "session_cookie" if scheme.get("in") == "cookie" else "bearer" if scheme.get("type") in ("http", "oauth2", "openIdConnect") else None
			if kind:
				out.append((kind, co.ev(spec, getattr(name, "line", 1) or 1)))
	return out


def _login_paths(co: Checkout, app: App) -> list[tuple[str, Evidence]]:
	out = []
	for rel, n, m in source(co, LOGIN_ROUTE, app.dir, {".py", ".ts", ".js"}):
		prefix = next((p[1] for p in map(ROUTER_PREFIX.search, co.lines(rel)) if p), "")
		out.append((re.sub(r"/+", "/", f"/{prefix}/{m[1]}"), co.ev(rel, n)))
	for rel, n, m in source(co, DJANGO_LOGIN, app.dir, {".py"}):
		out.append(("/" + m[1].lstrip("/"), co.ev(rel, n)))
	for route in _text_routes(co, app):
		if route.method == "POST" and re.search(rf"/{LOGIN_WORDS}/?$", route.path):
			out.append((route.path, co.ev(app.rel(route.file), route.line)))
	return out


def _text_routes(co: Checkout, app: App) -> list[base.Route]:
	"""Routes from the adapters that read files only (OpenAPI and the Next.js app router). Nothing is imported or run."""
	routes = []
	for adapter_id, _ in adapters_for(co, app):
		if adapter_id not in ("openapi_only", "nextjs"):
			continue
		entry = app_entry(co, app, adapter_id)
		try:
			routes += base.get(adapter_id).routes(AppCheckout(dir=co.root / app.dir, entry=entry.value if entry else None, env={}))
		except Refused:
			continue
	return routes


def roles(co: Checkout, gh: GitHub | None) -> list[Fact]:
	facts = []
	for app in _targets(co):
		prefix = f"apps.{app.name}.actors"
		enums = _role_enums(co, app)
		if enums:
			facts.append(ROLES.one(f"{prefix}.roles", Status.inferred, enums, "Several role enums. Which one names the roles the permission matrix uses?"))
		else:
			facts.append(ROLES.ask(f"{prefix}.roles", "No role enum found. Which roles should the permission matrix test, with one login each?"))
		tenants = [co.ev(rel, n) for rel, n, _ in source(co, TENANT_MODEL, app.dir, {".py", ".ts", ".prisma"})][:3]
		facts.append(ROLES.ask(f"{prefix}.other_tenant", "Which actor belongs to another tenant (org, workspace or team), so cross-tenant reads can be tried?", [], tenants))
		facts.append(ROLES.ask(f"{prefix}.suspended", "Which actor is suspended, and what status must its requests get?"))
	return facts


def _role_enums(co: Checkout, app: App) -> list[tuple[list[str], Evidence]]:
	out = []
	for rel, n, _ in source(co, PY_ROLE_ENUM, app.dir, {".py"}):
		members = []
		for line in co.lines(rel)[n:]:
			if line.strip() and not line.startswith((" ", "\t")):
				break
			if m := re.match(r"""^\s+([A-Za-z_]\w*)\s*=\s*(?:["']([\w-]+)["']|auto\(\)|\d+)""", line):
				members.append(m[2] or m[1].lower())
		if members:
			out.append((members, co.ev(rel, n)))
	for rel, n, m in source(co, TS_ROLE_ENUM, app.dir, {".ts", ".tsx", ".prisma"}):
		members = []
		for line in co.lines(rel)[n:]:
			if "}" in line:
				break
			if mm := re.match(r"""^\s*([A-Za-z_]\w*)\s*(?:=\s*["']([\w-]+)["'])?\s*,?\s*$""", line):
				members.append(mm[2] or mm[1].lower())
		if members:
			out.append((members, co.ev(rel, n)))
	for rel, n, m in source(co, TS_ROLE_UNION, app.dir, {".ts", ".tsx"}):
		out.append((re.findall(r"""["']([\w-]+)["']""", m[2]), co.ev(rel, n)))
	return out


def gate_names(co: Checkout, app: App) -> dict[str, Evidence]:
	"""Every name the app's routes depend on, with where it is first used: FastAPI Depends, DRF permission classes,
	auth decorators, and the deps the file-reading adapters list."""
	names: dict[str, Evidence] = {}
	for pattern in DEP_USES:
		for rel, n, m in source(co, pattern, app.dir, {".py"}):
			for name in re.split(r"[\s,&|()~]+", m[1]):
				name = name.split(".")[-1]
				if re.fullmatch(r"[A-Za-z_]\w*", name):
					names.setdefault(name, co.ev(rel, n))
	for route in _text_routes(co, app):
		for dep in route.deps:
			names.setdefault(dep, co.ev(app.rel(route.file), route.line))
	return names


def gate_classes(co: Checkout, app: App) -> dict[str, list[tuple[str, Evidence]]]:
	"""Gate class to the names that fall in it, matched by the adapter's default class globs (generic ones without one)."""
	adapters = {a for a, _ in adapters_for(co, app)}
	classes = base.get(next(iter(adapters))).default_gate_classes() if len(adapters) == 1 else {}
	classes = classes or GENERIC_CLASSES
	out: dict[str, list[tuple[str, Evidence]]] = {}
	for name, ev in gate_names(co, app).items():
		for cls, globs in classes.items():
			if any(re.fullmatch(re.escape(g).replace(r"\*", ".*"), name, re.IGNORECASE) for g in globs):
				out.setdefault(cls, []).append((name, ev))
	return out


def gates(co: Checkout, gh: GitHub | None) -> list[Fact]:
	facts = []
	for app in _targets(co):
		prefix = f"apps.{app.name}"
		classes = gate_classes(co, app)
		if classes:
			value = {cls: sorted({n for n, _ in hits}) for cls, hits in sorted(classes.items())}
			facts.append(GATES.inferred(f"{prefix}.gates.classes", value, [ev for hits in classes.values() for _, ev in hits]))
		else:
			facts.append(GATES.ask(f"{prefix}.gates.classes", "No gate dependencies found. Which names guard routes (auth, plan, permission, staff)?"))
		plan = [ev for _, ev in classes.get("plan", [])]
		paid = [{"method": r.method, "path": r.path} for r in _text_routes(co, app) if r.deps and set(r.deps) & {n for n, _ in classes.get("plan", [])}]
		if plan:
			facts.append(GATES.ask(f"{prefix}.actors.free_actor", "Which seeded account has no paid plan? Its name becomes the free actor.", [], plan[:3]))
			facts.append(GATES.ask(f"{prefix}.gates.control", "Which request must the free actor be refused, and with what status?", paid, plan[:3]))
		else:
			facts.append(GATES.ask(f"{prefix}.actors.free_actor", "No plan gate found. Is there a free or no-plan account that paid routes must refuse?", [None]))
		flags = [(rel, n, m[1]) for rel in env_examples(co, app) for n, line in enumerate(co.lines(rel), 1) if (m := FLAG_KEY.match(line))]
		if flags:
			facts.append(
				GATES.ask(
					f"{prefix}.scratch.env_set",
					"These flags may switch gates off. Which values must a scratch server run with?",
					[{key: "true" for _, _, key in flags}],
					[co.ev(rel, n) for rel, n, _ in flags],
				)
			)
	return facts

