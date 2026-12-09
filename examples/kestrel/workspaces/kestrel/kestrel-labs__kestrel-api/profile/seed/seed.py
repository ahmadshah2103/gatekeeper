"""PLACEHOLDER seed. Replace the SQL with inserts into your own schema.

The seed command pipes this script's output to psql in one transaction. A real seed creates three tenants (a paid one,
another paid one for cross-tenant checks, and a free one), every actor in config.yml with the run's password from
GATEKEEPER_ACTOR_PASSWORD, and each actor's membership and role. The suspended actor keeps a suspended membership.
This placeholder only prints the actor contract as SQL comments, so it runs anywhere and changes nothing.
"""

ACTORS = [
	("owner@paid.kestrel.test", "paid", "owner"),
	("admin@paid.kestrel.test", "paid", "admin"),
	("member@paid.kestrel.test", "paid", "member"),
	("viewer@paid.kestrel.test", "paid", "viewer"),
	("suspended@paid.kestrel.test", "paid", "suspended"),
	("owner@other.kestrel.test", "other", "owner"),
	("owner@free.kestrel.test", "free", "owner"),
	("member@free.kestrel.test", "free", "member"),
]

if __name__ == "__main__":
	for login, tenant, role in ACTORS:
		print(f"-- PLACEHOLDER: create {login} as {role} of the {tenant} tenant")
	print("SELECT 1;")
