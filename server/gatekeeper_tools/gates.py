"""The gate check: routes the PR adds or changes that carry a weaker gate than their siblings, and, on a live server of the
run, proof that each gated route class refuses the free actor while the control request still gets its refusal.

Routes and their gate classes come from the app's adapter, at head and at base. A route's siblings are the routes that
share the longest literal path prefix with it. A route lacks a class when at least half its siblings carry it and it does not.

The matrix first sends the config's control request as the free actor. When it does not get its status, the gate is off
on that server and the matrix proves nothing, so the tool refuses instead of passing. Then it sends, as the free actor,
every route of each class that must refuse that actor (the gate classes named in the actor's `expect`), and every
weaker route.
"""

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from gatekeeper_tools import artifacts, build, fence, procenv, runners, secrets
from gatekeeper_tools.adapters import base
from gatekeeper_tools.config import Workspace
from gatekeeper_tools.model import Artifact, RefusalCode, Refused, Run

PLACEHOLDER = "00000000-0000-4000-8000-000000000000"  # fills path parameters; a gate refuses before the id is looked up
WITH_BODY = {"POST", "PUT", "PATCH"}
REFUSED_ANYWAY = {401, 403}
INCONCLUSIVE = {400, 404, 405, 422}  # the request stopped beside the gate, so it shows neither a pass nor a refusal


@dataclass
class Target:
	"""A head route the check looks at, and why it counts as changed. An empty `why` means the PR leaves it alone."""

	route: base.GatedRoute
	why: list[str]
	siblings: int = 0
	lacks: list[str] = field(default_factory=list)
	profile: str = ""


def key(route: base.Route) -> tuple[str, str]:
	return route.method, route.path


def route_path(a: build.AppRef, r: base.Route) -> str:
	return str(Path(a.cfg.dir) / r.file).removeprefix("./")


def literal(path: str) -> list[str]:
	return [part for part in path.strip("/").split("/") if part and not part.startswith("{")]


def siblings(route: base.GatedRoute, others: list[base.GatedRoute]) -> list[base.GatedRoute]:
	"""The other routes that share the longest literal path prefix with route, one segment at least."""
	parts = literal(route.path)
	for depth in range(len(parts), 0, -1):
		found = [o for o in others if key(o) != key(route) and literal(o.path)[:depth] == parts[:depth]]
		if found:
			return found
	return []


def judge(t: Target, head_routes: list[base.GatedRoute]) -> None:
	sib = siblings(t.route, head_routes)
	counts = Counter(c for s in sib for c in s.gates)
	t.siblings = len(sib)
	t.lacks = sorted(c for c, n in counts.items() if n * 2 >= len(sib) and c not in t.route.gates)
	t.profile = ", ".join(f"{c} {counts[c]}/{len(sib)}" for c in sorted(counts)) or "no gate"


def routes_adapter(a: build.AppRef):
	adapter = next((base.get(x) for x in a.cfg.adapters if base.Cap.routes in base.get(x).capabilities), None)
	if adapter is None:
		raise Refused(RefusalCode.unsupported, f"no adapter of {a.short}.{a.name} ({a.cfg.adapters}) lists routes. Fall back to openapi_only or manual.")
	return adapter


def listing(a: build.AppRef, ws: Workspace, adapter, tree: Path, classes: dict[str, list[str]], python: Path | None = None) -> list[base.GatedRoute]:
	env = procenv.build(ws, a.profile, a.name, procenv.static_ctx(a.profile, tree, a.name), strict=False)
	return base.classify(adapter.routes(base.AppCheckout(dir=tree / a.cfg.dir, entry=a.cfg.entry, env=env, python=python)), classes)


def targets(run: Run, ws: Workspace, a: build.AppRef, adapter, classes: dict[str, list[str]]) -> tuple[list[base.GatedRoute], list[Target], dict]:
	"""Head routes, the ones the PR adds or changes, the diff's added lines, and how the base side was read.

	The base checkout is listed with its own venv, else with the head's, since a base build is rarely made. If that
	fails, a route counts as changed only when the diff touches its lines.
	"""
	tree = runners.head_tree(run, a)
	head_routes = listing(a, ws, adapter, tree, classes)
	added = runners.added_lines(tree, build.sha_of(run, a.slug, "base"), build.sha_of(run, a.slug, "head"))
	base_dir = runners.base_tree(run, a)
	head_python = tree / a.cfg.dir / ".venv" / "bin" / "python"
	borrow = head_python if head_python.exists() and not (base_dir / a.cfg.dir / ".venv").exists() else None
	try:
		before = {key(r): r for r in listing(a, ws, adapter, base_dir, classes, borrow)}
		how = "listed by the adapter"
	except Refused as exc:
		before, how = None, f"not listed, so only routes whose lines the diff touches count ({exc.refusal.reason[:300]})"
	found = []
	for r in head_routes:
		why = []
		old = before.get(key(r)) if before is not None else None
		if before is not None and old is None:
			why.append("new")
		elif old is not None and old.gates != r.gates:
			why.append(f"gates changed ({'+'.join(old.gates) or 'none'} -> {'+'.join(r.gates) or 'none'})")
		if not why and any(r.line <= n <= r.end_line for n in added.get(route_path(a, r), set())):
			why.append("endpoint lines changed")
		if why:
			found.append(Target(r, why))
	return head_routes, found, {"base_routes": how, "added": added}


def outcome(status: int, expected: set[int]) -> str:
	if status in expected or status in REFUSED_ANYWAY:
		return "refused"
	return "inconclusive" if status in INCONCLUSIVE else "reached"


class Matrix:
	"""Requests as the free actor on one live server of the run, logged in once and again after a 401."""

	def __init__(self, run: Run, ws: Workspace, a: build.AppRef, target: str):
		self.run, self.ws = run, ws
		self.t = fence.resolve(run, ws, target)
		if (self.t.app.slug, self.t.app.name) != (a.slug, a.name):
			raise Refused(RefusalCode.bad_input, f"{target} serves {self.t.app.short}.{self.t.app.name}, not {a.short}.{a.name}")
		actors, gates = a.cfg.actors, a.cfg.gates
		if not (actors and actors.free_actor and gates and gates.control):
			raise Refused(RefusalCode.not_configured, f"{a.short}.{a.name} needs actors.free_actor and gates.control for the matrix")
		self.free, self.control = actors.free_actor, gates.control
		fence.check_actor(self.t, self.free)
		self.refusing = {c: s for c, s in actors.roles[self.free].expect.items() if c in gates.classes}
		if not self.refusing:
			raise Refused(RefusalCode.not_configured, f"name the gate classes that must refuse {self.free} in actors.roles.{self.free}.expect, "
				f"as <class>: <status>. Classes: {sorted(gates.classes)}")
		self.auth = fence.session(run, ws, self.t, self.free)
		self.rows: list[tuple[str, str, str, int, str]] = []

	def send(self, method: str, path: str, label: str, expected: set[int]) -> tuple[int, str]:
		concrete = re.sub(r"\{[^}]+\}", PLACEHOLDER, path)
		fence.check_path(concrete)
		body, headers = (b"{}", {"Content-Type": "application/json"}) if method in WITH_BODY else (None, {})
		resp = fence.send(self.t, method, concrete, body, headers | {self.auth.header: self.auth.value})
		if resp.status == 401:
			self.auth = fence.login(self.run, self.ws, self.t, self.free)
			resp = fence.send(self.t, method, concrete, body, headers | {self.auth.header: self.auth.value})
		seen = (resp.status, outcome(resp.status, expected))
		self.rows.append((method, path, label, *seen))
		return seen

	def save(self, out: Path) -> Artifact:
		text = "".join("\t".join(map(str, row)) + "\n" for row in self.rows)
		head = f"# free actor {self.free} on {self.t.name}\nmethod\tpath\tlabel\tstatus\toutcome\n"
		return artifacts.write(out / "matrix.tsv", head + text, secrets.known(self.run, self.ws))


def candidate(run: Run, a: build.AppRef, t: Target, matrix: Matrix | None, seen: tuple[int, str] | None, lines: set[int], proof: list[dict],
	id: str) -> dict:
	r = t.route
	confirmed = matrix is not None and seen is not None and seen[1] == "reached"
	if t.lacks:
		title = f"{r.method} {r.path} carries a weaker gate than its siblings ({'+'.join(r.gates) or 'none'})"
		failure = f"The route carries {r.gates or 'no gate'}; its {t.siblings} sibling(s) carry {t.profile}, so it lacks {', '.join(t.lacks)}."
		missing = t.lacks
	else:
		missing = sorted(set(r.gates) & set(matrix.refusing))
		title = f"{r.method} {r.path} carries {'+'.join(r.gates)} but the free actor got through"
		failure = f"The route carries {r.gates}, and {', '.join(missing)} did not refuse the free actor."
	if confirmed:
		failure += f" As {matrix.free} it answered {seen[0]}, while the control {matrix.control.method} {matrix.control.path} was refused."
	if not t.why:
		failure += " The PR does not change this route."
	return runners.candidate(
		id=id,
		title=title,
		check=["GATE-SIBLING" if t.lacks else "GATE-CLASS"],
		owning_area="security",
		repo=a.slug,
		location={"path": route_path(a, r), "line": r.line, "end_line": r.end_line, "on_diff": any(r.line <= n <= r.end_line for n in lines)},
		severity={"code": "P1" if confirmed else "P2"},
		trigger=f"{r.method} {r.path} as the free actor" + (f" on {matrix.t.name}: {seen[0]}, {seen[1]}" if matrix and seen else ", static: the matrix did not run"),
		failure=failure,
		fix=f"Gate the route with {', '.join(missing)}, or record why every signed-in actor may reach it.",
		missing_test={"where": "the app's request tests", "input": f"{r.method} {r.path} as a free actor",
			"assert": f"refused with {sorted(set(matrix.refusing.values())) if matrix else 'the refusal status of the missing gate'}"},
		verification="verified_on_build" if confirmed else "read",
		proven_at={a.slug: build.sha_of(run, a.slug, "head")},
		proof=proof,
		security={"kind": "control_gap", "certainty": "confirmed" if confirmed else "traced", "confidence": 9 if confirmed else 8},
	)


def replay(matrix: Matrix, head_routes: list[base.GatedRoute], weaker: list[Target], out: Path) -> tuple[dict, dict[tuple[str, str], tuple[int, str]]]:
	"""Control first, then each refusing class's routes and each weaker route, once each. Returns the per-class proof and every result."""
	c = matrix.control
	status, _ = matrix.send(c.method, c.path, "control", {c.free_actor_status})
	if status != c.free_actor_status:
		art = matrix.save(out)
		raise Refused(RefusalCode.gate_off, f"the control {c.method} {c.path} gave {matrix.free} {status}, not {c.free_actor_status}: the gate is off on "
			f"{matrix.t.name}, so the matrix is inconclusive. Use a server with the gate on (scratch_up with env_set). Matrix: {art.path}")
	results: dict[tuple[str, str], tuple[int, str]] = {}
	classes = {}
	for cls, expect in sorted(matrix.refusing.items()):
		carried = [r for r in head_routes if cls in r.gates]
		for r in carried:
			if key(r) not in results:
				results[key(r)] = matrix.send(r.method, r.path, "+".join(r.gates), {s for g, s in matrix.refusing.items() if g in r.gates})
		classes[cls] = {"expected": expect, "routes": len(carried), **Counter(results[key(r)][1] for r in carried)}
	for t in weaker:
		if key(t.route) not in results:
			results[key(t.route)] = matrix.send(t.route.method, t.route.path, "weaker than siblings", set(matrix.refusing.values()))
	proof = {"control": {"request": f"{c.method} {c.path}", "status": status}, "classes": classes, "requests": len(matrix.rows)}
	return proof, results


def check(run: Run, ws: Workspace, a: build.AppRef, target: str | None) -> tuple[dict, list[Artifact], list[dict]]:
	adapter = routes_adapter(a)
	classes = a.cfg.gates.classes if a.cfg.gates else adapter.default_gate_classes()
	matrix = Matrix(run, ws, a, target) if target else None
	head_routes, changed, info = targets(run, ws, a, adapter, classes)
	for t in changed:
		judge(t, head_routes)
	weaker = [t for t in changed if t.lacks]
	out = runners.folder(run, "gate", f"{a.short}.{a.name}")
	arts = [artifacts.write(out / "routes-head.json", json.dumps([r.model_dump() for r in head_routes], indent=1), [])]
	data: dict = {"adapter": adapter.id, "routes": len(head_routes), "changed": len(changed), "base_routes": info["base_routes"],
		"weaker": [f"{t.route.method} {t.route.path} lacks {'+'.join(t.lacks)}" for t in weaker], "matrix": None}
	results: dict[tuple[str, str], tuple[int, str]] = {}
	if matrix:
		data["matrix"], results = replay(matrix, head_routes, weaker, out)
		arts.append(matrix.save(out))
	rows = [f"{t.route.method} {t.route.path}\t{'; '.join(t.why)}\t{'+'.join(t.route.gates) or 'none'}\tsiblings {t.siblings}: {t.profile}"
		f"\tlacks {'+'.join(t.lacks) or '-'}\t{results.get(key(t.route), 'not sent')}\n" for t in changed]
	arts.append(artifacts.write(out / "changed.tsv", f"# base routes {info['base_routes']}\n" + "".join(rows), []))
	# A weaker route the free actor was refused on at runtime is gated in its body: no candidate.
	keep = [t for t in weaker if results.get(key(t.route), (0, "not sent"))[1] != "refused"]
	by_key = {key(t.route): t for t in changed}
	kept = {key(t.route) for t in keep} | {key(t.route) for t in weaker}
	keep += [by_key.get(key(r)) or Target(r, []) for r in head_routes if key(r) not in kept and results.get(key(r), (0, ""))[1] == "reached"]
	ids = runners.ids(run, "GATE", [f"{t.route.method} {t.route.path}" for t in keep])
	proof = [{"path": runners.rel(run, Path(art.path))} for art in arts]
	found = [candidate(run, a, t, matrix, results.get(key(t.route)), info["added"].get(route_path(a, t.route), set()), proof,
		ids[f"{t.route.method} {t.route.path}"]) for t in keep]
	return data, arts, found
