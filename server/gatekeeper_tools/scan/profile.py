"""Sensitive-file tiers, UX tokens, and the tool recommender. All of it is proposal: inferred with evidence, or asked."""

import re
from pathlib import Path

from gatekeeper_tools.adapters import base
from gatekeeper_tools.config import Role
from gatekeeper_tools.github import GitHub
from gatekeeper_tools.scan.auth import gate_classes
from gatekeeper_tools.scan.checkout import Checkout, is_test, source
from gatekeeper_tools.scan.facts import Evidence, Fact, Scanner
from gatekeeper_tools.scan.stack import adapters_for

SENSITIVE = Scanner("sensitive")
UX = Scanner("ux")
TOOLS = Scanner("tools")

SENSITIVE_DIR = re.compile(
	r"^(auth\w*|login|oauth\w*|sso|sessions?|jwt|permissions?|rbac|acl|billing|payments?|stripe|subscriptions?|invoices?|checkout"
	r"|secrets?|crypto|security|middlewares?|migrations|alembic|infra|terraform|k8s|kubernetes|helm|deploy\w*)$",
	re.IGNORECASE,
)
SENSITIVE_FILE = re.compile(
	r"^((auth|session|login|oauth|jwt|permissions?|rbac|acl|billing|payments?|stripe|subscriptions?|security|middleware|secrets?|crypto)"
	r"([._-]\w+)*\.\w+|Dockerfile[\w.-]*|(docker-)?compose[\w.-]*\.ya?ml|CODEOWNERS)$",
	re.IGNORECASE,
)
DEPENDENCY_FILES = re.compile(r"(^|/)(pyproject\.toml|requirements[\w.-]*\.txt|uv\.lock|poetry\.lock|package\.json|pnpm-lock\.yaml|yarn\.lock|package-lock\.json|go\.(mod|sum)|Gemfile(\.lock)?|Cargo\.(toml|lock))$")
NOT_CODE = {".md", ".txt", ".png", ".jpg", ".svg", ".ico", ".lock"}
MAX_GLOBS = 60

COMPONENT_LIBS = {
	"@mui/material": "MUI",
	"@chakra-ui/react": "Chakra UI",
	"antd": "Ant Design",
	"@mantine/core": "Mantine",
	"@headlessui/react": "Headless UI",
	"bootstrap": "Bootstrap",
	"react-bootstrap": "Bootstrap",
	"@radix-ui/themes": "Radix Themes",
	"vuetify": "Vuetify",
}
TOKEN_FILE = re.compile(r"(^|/)(tailwind\.config\.(js|cjs|mjs|ts)|[\w.-]*tokens?\.json|theme\.(ts|js))$")
CSS_VARS = re.compile(r"^\s*(:root|\[data-theme[^\]]*\]|\.dark)\s*[,{]")
DARK = re.compile(r"""darkMode\s*:|prefers-color-scheme:\s*dark|^\s*\.dark\s*[,{]|@custom-variant\s+dark\b""")
UX_DOCS = re.compile(r"^(DESIGN|UX|STYLEGUIDE|design-system)[\w.-]*\.md$|^docs/(design|ux|style)[\w/.-]*\.md$", re.IGNORECASE)

STATE_WORDS = re.compile(r"state.?machine|\bTRANSITIONS\b|allowed_transitions|\bcan_transition\w*|\bfsm\b|\bxstate\b", re.IGNORECASE)
PROPERTY_WORDS = re.compile(r"\b(idempoten\w*|ledger|retry_?\w*|retries|quota|rate_?limit\w*|credits?_?(balance|remaining)|debit|refund)\b", re.IGNORECASE)


def sensitive(co: Checkout, gh: GitHub | None) -> list[Fact]:
	globs: dict[str, list[str]] = {}
	for rel in co.files:
		path = Path(rel)
		if is_test(rel) or path.suffix in NOT_CODE or {"docs", "examples"} & set(path.parts[:-1]):
			continue
		if rel.startswith(".github/workflows/"):
			globs.setdefault(".github/workflows/**", []).append(rel)
			continue
		hit = next((i for i, part in enumerate(path.parts[:-1]) if SENSITIVE_DIR.match(part)), None)
		if hit is not None:
			globs.setdefault("/".join(path.parts[: hit + 1]) + "/**", []).append(rel)
		elif SENSITIVE_FILE.match(path.name):
			globs.setdefault(rel, []).append(rel)
	facts = []
	if globs:
		chosen = sorted(globs)[:MAX_GLOBS]
		ev = [co.ev(globs[g][0], 1, f"{g}: {len(globs[g])} file(s), e.g. {globs[g][0]}") for g in chosen]
		facts.append(SENSITIVE.inferred("sensitive.tier1", chosen, ev))
	else:
		facts.append(SENSITIVE.ask("sensitive.tier1", "No path names auth, billing, permissions, migrations, secrets or infra. Which paths are sensitive?", [[]]))
	deps = [rel for rel in co.files if DEPENDENCY_FILES.search(rel) and not is_test(rel)]
	if deps:
		facts.append(SENSITIVE.inferred("sensitive.tier2", deps, [co.ev(d, 1, f"{d}: a dependency manifest or lockfile") for d in deps]))
	return facts


def ux(co: Checkout, gh: GitHub | None) -> list[Fact]:
	facts = []
	for app in (a for a in co.apps if a.role is Role.frontend):
		prefix = f"apps.{app.name}.ux"
		owned = [f for f in co.files if app.owns(f) and not is_test(f)]
		tokens = [(f, co.ev(f, 1, f"{f} is committed")) for f in owned if TOKEN_FILE.search(f)]
		tokens += [(f, co.ev(f, n)) for f, n, _ in source(co, CSS_VARS, app.dir, {".css", ".scss"})]
		if tokens:
			seen: dict[str, Evidence] = {}
			for f, ev in tokens:
				seen.setdefault(f, ev)
			facts.append(UX.inferred(f"{prefix}.tokens", [app.inner(f) for f in sorted(seen)], [seen[f] for f in sorted(seen)]))
		else:
			facts.append(UX.ask(f"{prefix}.tokens", "No Tailwind config, token file or CSS variables found. Where are the design tokens?", [[]]))
		libs = [(name, app.deps[dep].evidence) for dep, name in COMPONENT_LIBS.items() if dep in app.deps]
		if co.exists(components := app.rel("components.json")):
			libs.append(("shadcn/ui", co.ev(components, 1, "components.json (shadcn/ui) is committed")))
		if libs:
			facts.append(UX.found(f"{prefix}.component_library", sorted({n for n, _ in libs}), [e for _, e in libs]))
		facts.append(UX.ask(f"{prefix}.design_system", "What is the design system called, as reviews should name it?", [n for n, _ in libs], [e for _, e in libs]))
		dark = [co.ev(f, n) for f, n, _ in source(co, DARK, app.dir, {".css", ".scss", ".ts", ".js", ".cjs", ".mjs"})]
		dark += [app.deps[d].evidence for d in ("next-themes",) if d in app.deps]
		if dark:
			facts.append(UX.inferred(f"{prefix}.dark_mode", True, dark[:3]))
		else:
			facts.append(UX.ask(f"{prefix}.dark_mode", "No dark-mode styles found. Does the app have a dark mode?", [False]))
		if "eslint-plugin-jsx-a11y" in app.deps:
			facts.append(UX.found(f"{prefix}.a11y_lint", "eslint-plugin-jsx-a11y", [app.deps["eslint-plugin-jsx-a11y"].evidence]))
		docs = [(f, co.ev(f, 1, f"{f} is committed")) for f in co.files if UX_DOCS.match(f)]
		facts.append(UX.ask(f"{prefix}.rules_file", "Which house UX rules should reviews load?", [f for f, _ in docs], [e for _, e in docs]))
		facts.append(UX.ask(f"{prefix}.reference_apps", "Name three apps to compare against for the 3-app UX evidence rule."))
		facts.append(UX.ask(f"{prefix}.viewports", "Which viewport widths must every page work at?", [[320, 375, 720, 1440]]))
	return facts


def tools(co: Checkout, gh: GitHub | None) -> list[Fact]:
	backends = [a for a in co.apps if a.role is Role.backend]
	frontends = [a for a in co.apps if a.role is Role.frontend]
	if not co.apps:
		return [TOOLS.ask("tools", "No app found, so no tool can be recommended. Which checks should reviews run?")]
	facts = []
	app_ev = {a.name: (a.package or (a.frameworks[0].evidence if a.frameworks else co.ev(a.specs[0], 1, f"OpenAPI file {a.specs[0]}"))) for a in co.apps}
	not_backends, not_frontends = [a for a in co.apps if a not in backends], [a for a in co.apps if a not in frontends]

	routed_apps = [a for a in co.apps if any(base.Cap.routes in base.get(adapter).capabilities for adapter, _ in adapters_for(co, a))]
	routed = [ev for a in routed_apps for _, ev in adapters_for(co, a)]
	plan = [ev for a in routed_apps for _, ev in gate_classes(co, a).get("plan", [])]
	if plan and routed:
		facts.append(TOOLS.inferred("tools.gate_check", "on_trigger", routed[:1] + plan[:3]))
	elif backends:
		facts.append(TOOLS.ask("tools.gate_check", "No plan gate or route adapter found. Run the sibling-gate check anyway?", ["off", "on_trigger"], routed[:1] + plan[:3]))
	else:
		facts.append(TOOLS.inferred("tools.gate_check", "off", [app_ev[a.name] for a in not_backends]))

	openapi = [ev for a in backends for adapter, ev in adapters_for(co, a) if adapter in ("fastapi", "openapi_only")]
	if openapi:
		facts.append(TOOLS.inferred("tools.schemathesis", "on_trigger", openapi))
	elif backends:
		facts.append(TOOLS.ask("tools.schemathesis", "No OpenAPI document found. Is one served or committed?", ["off"]))
	else:
		facts.append(TOOLS.inferred("tools.schemathesis", "off", [app_ev[a.name] for a in not_backends]))

	if frontends:
		facts.append(TOOLS.inferred("tools.ux_grid", "always", [app_ev[a.name] for a in frontends]))
	else:
		facts.append(TOOLS.inferred("tools.ux_grid", "off", [app_ev[a.name] for a in not_frontends]))

	for tool, words, why in (("tla", STATE_WORDS, "state machines"), ("hypothesis", PROPERTY_WORDS, "retries, quotas, credits or ledgers")):
		hits = [co.ev(rel, n) for rel, n, _ in source(co, words)][:3]
		if hits:
			facts.append(TOOLS.inferred(f"tools.{tool}", "on_trigger", hits))
		else:
			facts.append(TOOLS.ask(f"tools.{tool}", f"No code mentions {why}. Leave {tool} off?", ["off", "on_trigger"]))
	return facts
