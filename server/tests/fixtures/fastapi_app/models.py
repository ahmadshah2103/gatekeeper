"""Scanner fixture: the role enum and the tenant model."""

from enum import StrEnum


class Role(StrEnum):
	OWNER = "owner"
	ADMIN = "admin"
	MEMBER = "member"


class Organization:
	plan: str | None = None
