"""DB and services for each backend app: CI `services:` and compose images, the DB engine and its extensions, and the
migrate and seed commands. CI images win over compose, since runs start services from the workspace's CI images."""

import re

from gatekeeper_tools.config import Role
from gatekeeper_tools.github import GitHub
from gatekeeper_tools.scan.checkout import App, Checkout, Located, env_examples, package_manager, runner_prefix, source
from gatekeeper_tools.scan.facts import Evidence, Fact, Scanner, Status
from gatekeeper_tools.scan.workflows import jobs, steps_for

SERVICES = Scanner("services")
COMPOSE = re.compile(r"^(docker-)?compose(\.[\w-]+)?\.ya?ml$")
KINDS = {"postgres": "postgres", "postgis": "postgres", "pgvector": "postgres", "timescale": "postgres", "redis": "redis", "valkey": "redis"}
KINDS |= {"mysql": "mysql", "mariadb": "mysql", "mongo": "mongo", "rabbitmq": "rabbitmq", "elasticsearch": "elasticsearch", "minio": "minio"}
ENGINE_SIGNS = [
	("postgres", re.compile(r"django\.db\.backends\.postgresql|postgres(ql)?(\+\w+)?://|provider\s*=\s*\"postgresql\"|\bpsycopg2?\b|\basyncpg\b")),
	("mysql", re.compile(r"django\.db\.backends\.mysql|mysql(\+\w+)?://|provider\s*=\s*\"mysql\"")),
	("sqlite", re.compile(r"django\.db\.backends\.sqlite3|sqlite(\+\w+)?:///|provider\s*=\s*\"sqlite\"")),
]
CREATE_EXT = re.compile(r"CREATE\s+EXTENSION\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`']?([\w-]+)", re.IGNORECASE)
DJANGO_EXT = re.compile(r"\b(CreateExtension\(\s*[\"']([\w-]+)[\"']|(\w+)Extension\(\s*\))")
DJANGO_EXT_NAMES = {"Trigram": "pg_trgm", "HStore": "hstore", "BtreeGin": "btree_gin", "BtreeGist": "btree_gist", "CIText": "citext"}
DJANGO_EXT_NAMES |= {"Unaccent": "unaccent", "Crypto": "pgcrypto", "Bloom": "bloom"}
MIGRATE = re.compile(r"(manage\.py migrate\b|alembic upgrade\b|prisma migrate deploy\b|db:migrate\b|knex migrate:latest\b|goose\b.*\bup\b|flyway migrate\b)")
SEED_SCRIPT = re.compile(r"^(db:)?seed[\w:-]*$")
DB_KINDS = {"postgres", "mysql", "mongo"}
REDIS_SIGNS = re.compile(r"redis(s)?://|^\s*\"?(ioredis|redis)\"?\s*[:=]", re.IGNORECASE)


def _kind(image: str) -> str:
	base = image.split("@")[0].split(":")[0].split("/")[-1].lower()
	return next((k for stem, k in KINDS.items() if stem in base), base)


def _name(key: str) -> str:
	name = re.sub(r"[^a-z0-9_-]+", "-", key.lower()).strip("-")[:24]
	return name if name[:1].isalpha() else f"svc-{name}"[:24]


def _images(co: Checkout) -> list[tuple[str, str, Evidence]]:
	"""(service name, image, evidence) from CI services first, then compose services that pull an image."""
	out = [(key, image, co.ev(j.file, line)) for j in jobs(co) for key, (image, line) in j.services.items()]
	for rel in co.files:
		if "/" not in rel and COMPOSE.match(rel) and isinstance(data := co.yaml(rel), dict):
			for key, svc in (data.get("services") or {}).items():
				if isinstance(svc, dict) and isinstance(image := svc.get("image"), Located) and "build" not in svc:
					out.append((str(key), str(image), co.ev(rel, image.line)))
	return out


def scan(co: Checkout, gh: GitHub | None) -> list[Fact]:
	backends = [a for a in co.apps if a.role is Role.backend]
	images = _images(co)
	facts = []
	for app in backends:
		prefix = f"apps.{app.name}"
		services, svc_fact = _services(images, prefix)
		facts.append(svc_fact)
		engine = _engine(co, app, services, svc_fact.evidence if services else [])
		facts.append(engine)
		if engine.value is not None or _migration_tool(co, app):
			if engine.value == "postgres" and (db_svc := next((s for s in services if _kind(s["image"]) == "postgres"), None)):
				facts.append(SERVICES.found(f"{prefix}.db.service", db_svc["name"], [svc_fact.evidence[services.index(db_svc)]]))
			facts.append(_extensions(co, app, prefix))
			facts.append(_migrate(co, app, prefix))
			facts.append(_seed(co, app, prefix))
		if not any(_kind(s["image"]) == "redis" for s in services) and (hit := next(_redis_hits(co, app), None)):
			facts.append(SERVICES.ask(f"{prefix}.services.redis", "The app talks to Redis, and no CI or compose service names an image. Which image?", ["redis:7"], [hit]))
	return facts


def _services(images: list[tuple[str, str, Evidence]], prefix: str) -> tuple[list[dict], Fact]:
	field = f"{prefix}.services"
	by_kind: dict[str, list[tuple[str, str, Evidence]]] = {}
	for key, image, ev in images:
		by_kind.setdefault(_kind(image), []).append((key, image, ev))
	chosen, evidence = [], []
	for options in by_kind.values():
		key, image, ev = options[0]  # CI entries come first
		chosen.append({"name": _name(key), "image": image})
		evidence.append(ev)
	if not chosen:
		return [], SERVICES.ask(field, "No CI services or compose images found. Which containers does the app need?", [[]])
	return chosen, SERVICES.found(field, chosen, evidence)


def _engine(co: Checkout, app: App, services: list[dict], svc_evidence: list[Evidence]) -> Fact:
	"""A database service image decides the engine. Without one, the engine the code and env examples name."""
	field = f"apps.{app.name}.db.engine"
	signs = [(engine, co.ev(rel, n)) for rel, n, m in _engine_hits(co, app) for engine, pat in ENGINE_SIGNS if pat.search(m[0])]
	from_images = [(kind, ev) for svc, ev in zip(services, svc_evidence, strict=True) if (kind := _kind(svc["image"])) in DB_KINDS]
	if from_images:
		kinds = {k for k, _ in from_images}
		options = from_images + [(k, ev) for k, ev in signs if k in kinds][:3]
	else:
		options = signs
	if options:
		return SERVICES.one(field, Status.found, options, "More than one database is named. Which one does the app run on?")
	if _migration_tool(co, app):
		return SERVICES.ask(field, "The app has migrations, and nothing names its database. Which engine?", ["postgres"])
	return SERVICES.ask(field, "No database found. Does the app need one, and which engine?", [None, "postgres"])


def _engine_hits(co: Checkout, app: App):
	suffixes = {".py", ".ts", ".js", ".prisma", ".toml", ".yml", ".yaml", ".example", ".sample", ".template"}
	any_engine = re.compile("|".join(p.pattern for _, p in ENGINE_SIGNS))
	yield from source(co, any_engine, app.dir, suffixes)
	for rel in env_examples(co, app):
		for n, line in enumerate(co.lines(rel), 1):
			if m := any_engine.search(line):
				yield rel, n, m


def _extensions(co: Checkout, app: App, prefix: str) -> Fact:
	field = f"{prefix}.db.extensions"
	found: dict[str, Evidence] = {}
	for rel, n, m in source(co, CREATE_EXT, app.dir, {".sql", ".py", ".ts", ".js"}):
		found.setdefault(m[1].lower(), co.ev(rel, n))
	for rel, n, m in source(co, DJANGO_EXT, app.dir, {".py"}):
		name = m[2] or DJANGO_EXT_NAMES.get(m[3] or "")
		if name:
			found.setdefault(name, co.ev(rel, n))
	if found:
		return SERVICES.found(field, sorted(found), [found[k] for k in sorted(found)])
	tool = _migration_tool(co, app)
	if tool:
		return SERVICES.inferred(field, [], [tool[1]])
	return SERVICES.ask(field, "Which Postgres extensions does the schema need? No migration creates one.", [[]])


def _migration_tool(co: Checkout, app: App) -> tuple[str, Evidence] | None:
	"""The migration tool and the file that shows it, with the usual command to apply every migration."""
	prefix = (runner_prefix(co, app) or ("", None))[0]
	if co.exists(ini := app.rel("alembic.ini")):
		return f"{prefix}alembic upgrade head", co.ev(ini, 1, "alembic.ini is committed")
	if co.exists(manage := app.rel("manage.py")) and "django" in app.deps:
		return f"{prefix}python manage.py migrate", co.ev(manage, 1, "manage.py is committed")
	if co.exists(schema := app.rel("prisma/schema.prisma")):
		pm = (package_manager(co, app) or ("npx",))[0]
		return f"{'npx' if pm == 'npm' else pm + ' exec'} prisma migrate deploy", co.ev(schema, 1, "prisma/schema.prisma is committed")
	return None


def _migrate(co: Checkout, app: App, prefix: str) -> Fact:
	field = f"{prefix}.db.migrate"
	from_ci = [(s.cmd, co.ev(s.file, s.line)) for kind in ("python", "node") for s in steps_for(co, app, kind, MIGRATE)]
	if from_ci:
		return SERVICES.one(field, Status.found, from_ci, "CI migrates in more than one way. Which command applies every migration?")
	if tool := _migration_tool(co, app):
		return SERVICES.inferred(field, tool[0], [tool[1]])
	return SERVICES.ask(field, "What command applies every migration to an empty database? Use ${DB_URL} or ${RUN_DB} for the target.")


def _seed(co: Checkout, app: App, prefix: str) -> Fact:
	field = f"{prefix}.db.seed"
	options = []
	pkg = app.rel("package.json")
	if co.exists(pkg):
		data = co.json(pkg)
		pm = (package_manager(co, app) or ("npm",))[0]
		for script in data.get("scripts") or {}:
			if SEED_SCRIPT.match(script):
				options.append(({"strategy": "command", "command": f"{pm} run {script}"}, co.ev(pkg, co.line_of(pkg, f'"{script}"') or 1)))
		if (data.get("prisma") or {}).get("seed"):
			options.append(({"strategy": "command", "command": f"{'npx' if pm == 'npm' else pm + ' exec'} prisma db seed"}, co.ev(pkg, co.line_of(pkg, '"seed"') or 1)))
	makefile = app.rel("Makefile")
	if co.exists(makefile) and (line := co.line_of(makefile, re.compile(r"^seed[\w-]*:"))):
		target = co.lines(makefile)[line - 1].split(":")[0]
		options.append(({"strategy": "command", "command": f"make {target}"}, co.ev(makefile, line)))
	if options:
		return SERVICES.one(field, Status.inferred, options, "Which seed command should runs use?")
	return SERVICES.ask(
		field,
		"No seed command found. Seed actors with a profile SQL file, a profile script, or no seed?",
		[{"strategy": "sql", "path": ".gatekeeper/profile/seed/actors.sql"}, {"strategy": "none"}],
	)


def _redis_hits(co: Checkout, app: App):
	if "redis" in app.deps:
		yield app.deps["redis"].evidence
	for rel in env_examples(co, app):
		for n, line in enumerate(co.lines(rel), 1):
			if REDIS_SIGNS.search(line):
				yield co.ev(rel, n)
