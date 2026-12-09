"""The openapi_only adapter: routes read from an OpenAPI (or Swagger 2) file committed in the checkout.

`entry` is the file's path inside the app dir. An operation's deps are the security scheme names and scopes it requires,
from its own `security` or else the document's; `security: []` makes it public. Alternatives are merged, because the
schema cannot say which one a caller uses, so a gate that one alternative names counts for the operation. Paths are
as the document writes them, without a server prefix.
"""

from gatekeeper_tools.adapters import specfile
from gatekeeper_tools.adapters.base import AppCheckout, Cap, Route
from gatekeeper_tools.model import RefusalCode, Refused

METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")


def _deps(security: list[dict] | None) -> list[str]:
	return list(dict.fromkeys(n for req in security or [] for scheme, scopes in req.items() for n in (scheme, *(scopes or []))))


class OpenApiOnlyAdapter:
	id = "openapi_only"
	capabilities = frozenset({Cap.routes, Cap.openapi})

	def default_gate_classes(self) -> dict[str, list[str]]:
		return {
			"auth": ["*auth*", "*bearer*", "*jwt*", "*session*", "*cookie*", "*token*", "*api*key*"],
			"perm": ["*permission*", "*admin*", "*:write", "write:*"],
			"plan": ["*plan*", "*paid*", "*billing*", "*subscription*", "*credits*"],
		}

	def _open(self, app: AppCheckout) -> tuple[str, dict, object]:
		rel, doc, root = specfile.open_entry(app, self.id, "the OpenAPI file")
		if not isinstance(doc, dict) or not {"openapi", "swagger"} & doc.keys() or not isinstance(doc.get("paths"), dict):
			raise Refused(RefusalCode.bad_input, f"{rel} is not an OpenAPI document with paths")
		return rel, doc, root

	def openapi(self, app: AppCheckout) -> dict:
		return self._open(app)[1]

	def routes(self, app: AppCheckout) -> list[Route]:
		rel, doc, root = self._open(app)
		_, paths = specfile.item(root, "paths")
		out = []
		for url, path_item in doc["paths"].items():
			path_item = path_item or {}
			if "$ref" in path_item:
				raise Refused(RefusalCode.unsupported, f"{rel}: path {url} is a $ref. Inline it, or bundle the document first.")
			_, item_node = specfile.item(paths, url)
			for method in (m for m in METHODS if m in path_item):
				op = path_item[method] or {}
				line, end = specfile.lines(*specfile.item(item_node, method))
				deps = _deps(op.get("security", doc.get("security")))
				name = op.get("operationId") or f"{method.upper()} {url}"
				out.append(Route(method=method.upper(), path=url, name=name, file=rel, line=line, end_line=end, deps=deps))
		return sorted(out, key=lambda r: (r.path, r.method))
