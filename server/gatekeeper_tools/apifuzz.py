"""Schemathesis on the PR's new and changed API operations, against one of the run's own backends.

The head and base OpenAPI documents come from the app's adapter, read from the head and base checkouts. Only operations
that are new on head, or whose contract changed, are fuzzed. Actors log in through the server; the hooks read their
sessions from a mode-600 file that is deleted after the run, so no secret reaches a command line or the env.
"""

import json
import os
import re
from typing import Literal

from pydantic import BaseModel

from gatekeeper_tools import artifacts, build, fence, procenv, secrets, toolbin, toolcache, worktrees
from gatekeeper_tools.adapters import base as adapters
from gatekeeper_tools.config import Role, Workspace
from gatekeeper_tools.model import Artifact, RefusalCode, Refused, Run

METHODS = ("get", "put", "post", "patch", "delete")
CUSTOM = ("no_plan_refusal", "cross_tenant_read")
REFUSED = {401, 402, 403, 404}
HOOKS = toolbin.ASSETS / "schemathesis"
GRACE = 120
SECTION = re.compile(r"^_{3,} (.+?) _{3,}$", re.MULTILINE)
CHECK = re.compile(r"^- .+?\n(.*?)(?=^- |^\[\d{3}\]|^Reproduce with|^\d+\. Test Case ID|\Z)", re.DOTALL | re.MULTILINE)
CURL = re.compile(r"(curl -X [^\n]+)")


class Op(BaseModel):
	kind: Literal["new", "changed", "removed"]
	method: str
	path: str
	operation_id: str

	@property
	def name(self) -> str:
		return f"{self.method} {self.path}"


def _ops(doc: dict) -> dict[tuple[str, str], tuple[str, str]]:
	out = {}
	for path, item in (doc.get("paths") or {}).items():
		for method, op in (item or {}).items():
			if method.lower() in METHODS and isinstance(op, dict):
				contract = {k: op.get(k) for k in ("parameters", "requestBody", "responses", "security")} | {"shared": item.get("parameters")}
				out[(method.upper(), path)] = (op.get("operationId", ""), json.dumps(contract, sort_keys=True))
	return out


def delta(base: dict, head: dict) -> list[Op]:
	"""Operations new on head, changed in contract (parameters, body, responses, security, or a component schema they
	reference), and removed. Summaries and descriptions do not count."""
	b, h = _ops(base), _ops(head)
	schemas_b = (base.get("components") or {}).get("schemas") or {}
	schemas_h = (head.get("components") or {}).get("schemas") or {}
	moved = {k for k in schemas_b.keys() | schemas_h.keys() if json.dumps(schemas_b.get(k), sort_keys=True) != json.dumps(schemas_h.get(k), sort_keys=True)}
	rows = []
	for (method, path), (oid, contract) in sorted(h.items()):
		if (method, path) not in b:
			rows.append(Op(kind="new", method=method, path=path, operation_id=oid))
		elif b[(method, path)][1] != contract or any(f'"#/components/schemas/{s}"' in contract for s in moved):
			rows.append(Op(kind="changed", method=method, path=path, operation_id=oid))
	rows += [Op(kind="removed", method=m, path=p, operation_id=oid) for (m, p), (oid, _) in sorted(b.items()) if (m, p) not in h]
	return rows


def _schemas(run: Run, ws: Workspace, a: build.AppRef) -> tuple[dict, dict]:
	adapter = next((adapters.get(i) for i in a.cfg.adapters if adapters.Cap.openapi in adapters.get(i).capabilities), None)
	if adapter is None:
		raise Refused(RefusalCode.unsupported, f"no adapter of {a.short}.{a.name} ({a.cfg.adapters}) gives an OpenAPI document. fastapi and openapi_only do.")
	trees = {"head": worktrees.path(run, a.short, "head"), "base": worktrees.checkout(run, a.slug, a.short, "base", build.sha_of(run, a.slug, "base"))[0]}
	docs = {}
	for side, tree in trees.items():
		env = procenv.build(ws, a.profile, a.name, procenv.static_ctx(a.profile, tree, a.name), strict=False)
		try:
			docs[side] = adapter.openapi(adapters.AppCheckout(dir=tree / a.cfg.dir, entry=a.cfg.entry, env=env))
		except Refused as exc:
			if side == "head" or exc.refusal.code != RefusalCode.not_found:
				raise
			docs[side] = {}  # the PR adds the schema file: every operation is new
	return docs["head"], docs["base"]


def _actors(target: fence.Target, actor: str | None) -> dict[str, str]:
	"""Primary, free and other-tenant roles, as the app's config names them. Empty when the app has no login."""
	cfg = target.app.cfg
	if not cfg.auth or cfg.auth.kind == "none" or not cfg.actors:
		if actor not in (None, fence.ANON):
			raise Refused(RefusalCode.not_configured, f"{target.name} has no auth to log {actor} in with")
		return {}
	named = {"free": cfg.actors.free_actor, "other": cfg.actors.other_tenant}
	primary = actor or next((r for r in cfg.actors.roles if r not in named.values()), next(iter(cfg.actors.roles)))
	if primary == fence.ANON:
		return {}
	return {k: v for k, v in ({"primary": primary} | named).items() if v}


def candidates(report: dict, log: str) -> list[dict]:
	"""One SCH-n candidate per operation and failed check, from the JSON report, with the check's detail and the
	reproduce command from that operation's section of the run log."""
	sections = dict(zip(*[iter(SECTION.split(log)[1:])] * 2, strict=True))
	found = []
	for failure in report.get("failures", []):
		for op in failure["operations"]:
			text = sections.get(op, "")
			block = next((m.group(1) for m in CHECK.finditer(text) if m.group(0).startswith(f"- {failure['code']} ")), "")
			curl = CURL.search(text)
			found.append({
				"id": f"SCH-{len(found) + 1}",
				"operation": op,
				"check": f"{failure['code']} {failure['title']}",
				"area": "security" if any(c in failure["title"] for c in CUSTOM) else "code",
				"detail": " ".join(block.split())[:700],
				"reproduce": curl.group(1)[:400] if curl else None,
			})
	return found


def fuzz(run: Run, ws: Workspace, target: str | None, budget: int, max_examples: int, paid_ops: list[str], actor: str | None) -> tuple[dict, list[Artifact]]:
	t = fence.resolve(run, ws, target)
	if t.app.cfg.role != Role.backend:
		raise Refused(RefusalCode.bad_input, f"{t.name} is a {t.app.cfg.role}; Schemathesis needs a backend")
	head, base = _schemas(run, ws, t.app)
	ops = delta(base, head)
	out = toolbin.out_dir(run.folder / "schemathesis")
	hide = secrets.known(run, ws)
	arts = [artifacts.write(out / "ops.json", json.dumps([o.model_dump() for o in ops], indent=1), hide)]
	fuzzed = [o for o in ops if o.kind != "removed"]
	data = {"target": t.name, "folder": str(out), "ops": [f"{o.kind} {o.name}" for o in ops], "fuzzed": [o.name for o in fuzzed]}
	if not fuzzed:
		return data | {"nothing_to_fuzz": True}, arts
	unknown = sorted(set(paid_ops) - {f"{m} {p}" for m, p in _ops(head)})
	if unknown:
		raise Refused(RefusalCode.bad_input, f"paid_ops {unknown} are not operations of the head schema; write them as `METHOD /path`")
	st = toolcache.require("schemathesis")
	schema = out / "openapi-head.json"
	schema.write_text(json.dumps(head, indent=1))
	roles = _actors(t, actor)
	auth = secrets.folder(run) / f"schemathesis-{out.name}.json"
	sessions = {k: fence.session(run, ws, t, role) for k, role in roles.items()}
	secrets.write_private(auth, json.dumps({k: {"header": s.header, "value": s.value} for k, s in sessions.items()}))
	hide = secrets.known(run, ws)
	gates = t.app.cfg.gates
	refused = REFUSED | ({gates.control.free_actor_status} if gates and gates.control else set())
	env = {k: os.environ[k] for k in procenv.BASE_KEYS if k in os.environ} | fence.NO_EGRESS
	env |= {"PYTHONPATH": str(HOOKS), "SCHEMATHESIS_HOOKS": "gk_hooks", "GK_AUTH_FILE": str(auth), "GK_PAID_OPS": json.dumps(paid_ops),
		"GK_REFUSED": json.dumps(sorted(refused))}
	phases = "examples,coverage,fuzzing" + (",stateful" if len(fuzzed) > 1 else "")
	# Schemathesis caches failing requests, signed headers included, for `st replay`. Keep nothing it could leak.
	(out / "schemathesis.toml").write_text("[cache]\nenabled = false\n")
	argv = [str(st), "--config-file", str(out / "schemathesis.toml"), "run", str(schema), "--origin", t.url, *(x for o in fuzzed for x in ("--include-name", o.name)), "-c", "all",
		"--max-time", str(budget), "-n", str(max_examples), "--phases", phases, "--continue-on-failure", "--request-timeout", "20",
		"--workers", "1", "--output-sanitize", "true", "--no-color", "--seed", "2412", "--generation-database", "none", "--report", "json",
		"--report-dir", str(out), "--report-json-path", str(out / "report.json")]
	try:
		with build.heavy(f"{run.id} schemathesis {t.name}"):
			code, log = toolbin.run(argv, out, env, budget + GRACE)
	finally:
		auth.unlink(missing_ok=True)
	log = secrets.redact(log, hide)
	arts.append(artifacts.write(out / "run.log", f"$ st run ... ({len(fuzzed)} operations on {t.name})\n# exit {code}\n{log}", hide))
	secrets.redact_file(out / "report.json", hide)
	report = json.loads((out / "report.json").read_text()) if (out / "report.json").is_file() else {}
	found = candidates(report, log)
	arts.append(artifacts.write(out / "candidates.json", json.dumps(found, indent=1), hide))
	if code not in (0, 1):
		raise Refused(RefusalCode.command_failed, f"schemathesis {'timed out' if code is None else f'exited {code}'}. Log {out / 'run.log'}: {log.strip()[-600:]}")
	return data | {
		"exit": code,
		"actors": roles,
		"paid_ops": paid_ops,
		"stop_reason": report.get("stop_reason"),
		"cases": (report.get("test_cases") or {}).get("generated"),
		"failures": {f"{f['code']} {f['title']}": f["count"] for f in report.get("failures", [])},
		"errors": {e["title"]: e["count"] for e in report.get("errors", [])},
		"candidates": found,
	}, arts
