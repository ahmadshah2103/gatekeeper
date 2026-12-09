# Django and DRF pitfalls

See [the README](README.md) for how to cite an item and what **Checked by** means.

| ID | Pitfall | Look for | Checked by |
|---|---|---|---|
| PF-DJANGO-1 | An action or view drops the viewset's plan or permission class | `@action(..., permission_classes=[IsAuthenticated])` or a `get_permissions()` override that returns fewer classes than the class attribute | `gate_check` |
| PF-DJANGO-2 | A write view left open | `AllowAny` or `permission_classes = []` on a view that creates, changes or deletes | `gate_check`; read |
| PF-DJANGO-3 | A row looked up by primary key alone | `Model.objects.get(pk=...)` or `get_object_or_404(Model, pk=...)` with the pk from the URL and no tenant in the lookup | `SG-RULE-orm-lookup-by-id-only` |
| PF-DJANGO-4 | A queryset not scoped to the caller | `queryset = Model.objects.all()` on a viewset with no `get_queryset()` that filters by the caller's org or owner | read |
| PF-DJANGO-5 | SQL text built from input | An f-string, `%` or `.format` inside `.raw(...)`, `.extra(...)`, `RawSQL(...)` or `cursor.execute(...)` | `SG-RULE-sql-built-from-string` |
| PF-DJANGO-6 | A secret written to a log | A logger or `print` call given `settings.*_SECRET`, a token or a password | `SG-RULE-secret-in-log` |
| PF-DJANGO-7 | A serializer that takes fields the caller must not set | `fields = "__all__"`, or `org`, `owner`, `plan` or `is_staff` writable instead of read-only | read |
| PF-DJANGO-8 | Queries per row | A serializer field or loop that follows a relation without `select_related` or `prefetch_related` on the view's queryset | read |
| PF-DJANGO-9 | Markup trusted from data | `mark_safe(...)` or `format_html` with a pre-formatted string built from user data | read |
| PF-DJANGO-10 | A migration that cannot go back or locks a big table | `RunPython` with no `reverse_code`, or a new non-null column with no default on a large table | read |
| PF-DJANGO-11 | A side effect outside the transaction | An email, charge or task enqueued in `save()` or a signal before the transaction commits, instead of in `transaction.on_commit` | read |
| PF-DJANGO-12 | An object check that never runs | A custom `APIView` that loads the object itself, so `has_object_permission` is never called | read |
