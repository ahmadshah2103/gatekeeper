"""Schemathesis hooks that run_schemathesis loads with SCHEMATHESIS_HOOKS=gk_hooks.

GK_AUTH_FILE names a mode-600 JSON file of logged-in actors, {"primary"|"free"|"other": {"header", "value"}}, which the
tool deletes after the run. The primary actor signs every generated request. Two checks replay a request as another actor:

  no_plan_refusal     for each operation in GK_PAID_OPS ("METHOD /path" as the schema writes it), the free actor must
                      get one of the statuses in GK_REFUSED. Anything else means a paid-only operation served it.
  cross_tenant_read   a GET with a path parameter that served the primary actor must not serve another tenant's actor
                      the same body.
"""

import json
import os
from pathlib import Path

import requests
import schemathesis

AUTH = json.loads(Path(os.environ["GK_AUTH_FILE"]).read_text()) if os.environ.get("GK_AUTH_FILE") else {}
PAID = set(json.loads(os.environ.get("GK_PAID_OPS", "[]")))
REFUSED = set(json.loads(os.environ.get("GK_REFUSED", "[401, 402, 403, 404]")))
SIGNED = {"cookie", "authorization", "content-length"}

if "primary" in AUTH:

	@schemathesis.auth()
	class Primary:
		def get(self, case, ctx):
			return AUTH["primary"]

		def set(self, case, data, ctx):
			case.headers = case.headers or {}
			case.headers[data["header"]] = data["value"]


def _replay(response, who):
	req = response.request
	headers = {k: v for k, v in req.headers.items() if k.lower() not in SIGNED} | {who["header"]: who["value"]}
	return requests.request(req.method, req.url, data=req.body, headers=headers, timeout=30, allow_redirects=False)


def _op(case):
	return f"{case.operation.method.upper()} {case.operation.path}"


@schemathesis.check
def no_plan_refusal(ctx, response, case):
	"""Paid-only operations must refuse the free actor."""
	if _op(case) not in PAID or "free" not in AUTH:
		return
	got = _replay(response, AUTH["free"]).status_code
	if got not in REFUSED:
		raise AssertionError(f"the free actor got {got} on paid-only {_op(case)} (the primary actor got {response.status_code}); expected one of {sorted(REFUSED)}")


@schemathesis.check
def cross_tenant_read(ctx, response, case):
	"""A GET with a path parameter that served the primary actor must not serve another tenant the same body."""
	if "other" not in AUTH or case.operation.method.upper() != "GET" or "{" not in case.operation.path or not 200 <= response.status_code < 300:
		return
	r = _replay(response, AUTH["other"])
	if 200 <= r.status_code < 300 and r.content == response.content and len(r.content) > 2:
		raise AssertionError(f"another tenant's actor got the same {len(r.content)}-byte body ({r.status_code}) on {_op(case)}")
