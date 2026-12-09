# OpenAPI pitfalls

For apps reviewed through their OpenAPI document. See [the README](README.md) for how to cite an item and what **Checked by** means.

| ID | Pitfall | Look for | Checked by |
|---|---|---|---|
| PF-OPENAPI-1 | A new operation inherits a weaker requirement | An operation with no `security` of its own, so it gets the document's global requirement without the plan or permission scope its siblings name | `gate_check` |
| PF-OPENAPI-2 | Auth switched off for one operation | `security: []` on an operation that reads or writes tenant data | `gate_check`; read |
| PF-OPENAPI-3 | The document and the server disagree | A scope or status the document promises that the server does not enforce or return | `run_schemathesis` |
| PF-OPENAPI-4 | A change that breaks existing clients | A new required request field, a removed response field, or a narrowed enum on an operation clients already call | read; `run_schemathesis` |
| PF-OPENAPI-5 | Refusals left undocumented | An operation behind a gate with no 401, 403 or 402 response, so clients cannot tell a refusal from a failure | read |
