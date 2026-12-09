"""Which conditional tools fire on a diff. A pure function of the PR's files, its added lines, and the repo's config.

Each tool has a built-in rule; a repo's `triggers` config replaces it. Tests and docs never fire a tool on their own.
"""

import re
from fnmatch import fnmatch

from pydantic import BaseModel

from gatekeeper_tools.config import RepoConfig, Role, Switch, Tools, Trigger
from gatekeeper_tools.github import PrFile
from gatekeeper_tools.runs import TEST_PATH

DOC_PATH = re.compile(r"\.(md|mdx|rst|txt)$|(^|/)docs?/", re.IGNORECASE)
ROUTE_WORDS = [
	r"@\w+\.(get|post|put|patch|delete|route|api_route)\(",
	r"include_router\(|add_url_rule\(|\bre_path\(|\bpath\(|urlpatterns",
	r"(?<!@)\brouter\.(get|post|put|patch|delete|use)\(",
	r"@(Get|Post|Put|Patch|Delete|Request)Mapping",
	r"\bDepends\(|permission_classes|dependencies\s*=",
]
UI_FILES = ["*.tsx", "*.jsx", "*.vue", "*.svelte", "*.css", "*.scss", "*.html"]
DEFAULTS: dict[str, Trigger] = {
	"gate_check": Trigger(paths=["*routes/*", "*routers/*", "*endpoints/*", "*urls.py", "*dependencies.py"], words=ROUTE_WORDS),
	"semgrep": Trigger(paths=["*"]),
	"hypothesis": Trigger(
		paths=["*retry*", "*ledger*", "*usage*", "*credit*", "*billing*", "*metering*", "*rate_limit*", "*quota*"],
		words=[r"\b(retr(y|ies)|attempts?|ledger|usage|counter|quota|credits?|rate_?limit|failure_rate|success_rate)\b"],
		min_words=3,
	),
	"schemathesis": Trigger(paths=["*schema*", "*openapi*", "*serializers*", "*routes/*", "*routers/*", "*endpoints/*"], words=ROUTE_WORDS),
	"tla": Trigger(
		paths=["*worker*", "*workflow*", "*queue*", "*jobs*", "*orchestrat*", "*idempot*", "*lease*", "*retry*", "*scheduler*"],
		words=[r"\b(status|state|lease|idempoten\w*|retry|backoff|dedup\w*|lock)\b"],
		min_words=5,
		both=True,
	),
	"ux_grid": Trigger(paths=UI_FILES),
	"bombadil": Trigger(paths=UI_FILES),
}
# The apps whose files a tool looks at, by role. None looks at every app. Logic checks also read a library's code.
ROLE: dict[str, tuple[Role, ...] | None] = {
	"gate_check": (Role.backend,),
	"semgrep": None,
	"hypothesis": (Role.backend, Role.library),
	"schemathesis": (Role.backend,),
	"tla": (Role.backend, Role.library),
	"ux_grid": (Role.frontend,),
	"bombadil": (Role.frontend,),
}
SHOWN = 6


class Decision(BaseModel):
	fire: bool
	why: str


def added_lines(patch: str | None) -> list[str]:
	return [line[1:] for line in (patch or "").splitlines() if line.startswith("+") and not line.startswith("+++")]


def _role_of(config: RepoConfig, path: str) -> Role | None:
	"""The role of the app whose dir holds the path, by the longest dir. None when no app holds it."""
	best, depth = None, -1
	for app in config.apps.values():
		prefix = app.dir.strip("/")
		if prefix in ("", "."):
			prefix_depth = 0
		elif path == prefix or path.startswith(prefix + "/"):
			prefix_depth = prefix.count("/") + 1
		else:
			continue
		if prefix_depth > depth:
			best, depth = app.role, prefix_depth
	return best


def _matches(rule: Trigger, files: list[PrFile]) -> tuple[list[str], dict[str, int]]:
	paths = [f.path for f in files if any(fnmatch(f.path.lower(), glob.lower()) for glob in rule.paths)]
	text = "\n".join(line for f in files for line in added_lines(f.patch))
	words = {w: n for w in rule.words if (n := len(re.findall(w, text, re.IGNORECASE)))}
	return paths, words


def decide(tool: str, config: RepoConfig, files: list[PrFile]) -> Decision:
	switch: Switch = getattr(config.tools, tool)
	roles = ROLE[tool]
	role = " or ".join(roles or ())
	if roles and not set(roles) & {app.role for app in config.apps.values()}:
		return Decision(fire=False, why=f"no {role} app")
	if switch is Switch.off:
		return Decision(fire=False, why="off in config")
	if switch is Switch.always:
		return Decision(fire=True, why="always on in config")
	source = [f for f in files if not TEST_PATH.search(f.path) and not DOC_PATH.search(f.path)]
	if roles:
		source = [f for f in source if _role_of(config, f.path) in roles]
	rule = config.triggers.get(tool, DEFAULTS[tool])
	paths, words = _matches(rule, source)
	count = sum(words.values())
	path_hit, word_hit = bool(paths), count >= rule.min_words
	fire = (path_hit and word_hit) if rule.both else (path_hit or word_hit)
	parts = []
	if paths:
		parts.append(f"paths {', '.join(paths[:SHOWN])}{' and more' if len(paths) > SHOWN else ''}")
	if words:
		parts.append(f"{count} word hit(s), {rule.min_words} needed")
	if not parts:
		parts.append(f"no matching {role or 'source'} change" if source else f"no {role or 'source'} change outside tests and docs")
	return Decision(fire=fire, why="; ".join(parts))


def compute(configs: dict[str, RepoConfig], files: dict[str, list[PrFile]]) -> dict[str, dict]:
	"""Per tool: fire when any repo fires, with each repo's reason."""
	out = {}
	for tool in Tools.model_fields:
		per_repo = {slug: decide(tool, configs[slug], files[slug]) for slug in configs}
		out[tool] = {"fire": any(d.fire for d in per_repo.values()), "why": {slug: d.why for slug, d in per_repo.items()}}
	return out
