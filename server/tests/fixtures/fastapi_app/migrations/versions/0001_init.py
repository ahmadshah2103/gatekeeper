"""Scanner fixture: a migration that creates the extensions the schema needs."""

from alembic import op


def upgrade():
	op.execute("CREATE EXTENSION IF NOT EXISTS vector")
	op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
