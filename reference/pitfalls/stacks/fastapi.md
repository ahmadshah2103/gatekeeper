# FastAPI pitfalls

See [the README](README.md) for how to cite an item and what **Checked by** means.

| ID | Pitfall | Look for | Checked by |
|---|---|---|---|
| PF-FASTAPI-1 | A paid or privileged route carries a weaker dependency than its siblings | A new endpoint whose `Depends(...)` lacks the plan or permission dependency the routes beside it carry | `gate_check` |
| PF-FASTAPI-2 | A route added outside the gated router | An endpoint on `app` or a bare `APIRouter()` while its siblings sit on a router with `dependencies=[...]` | `gate_check` |
| PF-FASTAPI-3 | A row loaded by the id in the path with no tenant filter | `WHERE id = %s` alone, or `session.get(Model, id)` with no check of the row's org or owner before it is returned | `SG-RULE-sql-lookup-by-id-only` for SQL text; read for ORM calls |
| PF-FASTAPI-4 | SQL text built from input | An f-string, `%` or `.format` inside `execute(...)` or `text(...)` | `SG-RULE-sql-built-from-string` |
| PF-FASTAPI-5 | A secret written to a log | A logger or `print` call given a token, key, password or signing secret | `SG-RULE-secret-in-log` |
| PF-FASTAPI-6 | Exception text sent to the client | `HTTPException(detail=str(e))` or an f-string of the exception | `SG-RULE-exception-text-in-response` |
| PF-FASTAPI-7 | Blocking work inside `async def` | `requests`, `time.sleep`, sync DB drivers or file reads in an async endpoint, which stall every request on the worker | read |
| PF-FASTAPI-8 | An ORM object returned without a response model | A new endpoint returning a model instance with no `response_model`, so private columns (password hashes, tokens) reach the client | read |
| PF-FASTAPI-9 | Work that runs twice on retry | A background task or webhook handler that charges, sends or counts without an idempotency key | read; `run_hypothesis` for counters |
| PF-FASTAPI-10 | A gate a flag can switch off | A new setting that disables plan or permission checks, read at import so tests and scratch servers never see it on | read |
| PF-FASTAPI-11 | A migration that cannot go back | An Alembic revision with an empty `downgrade()`, or one that drops or retypes a column in the same deploy as the code that stops using it | read |
| PF-FASTAPI-12 | Credentialed CORS for every origin | `allow_origins=["*"]` or a reflected origin together with `allow_credentials=True` | read |
