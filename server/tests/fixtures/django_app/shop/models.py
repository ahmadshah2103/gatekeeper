"""Scanner fixture: the role choices. The fixture's settings do not install this app, so Django never loads it."""

from django.db import models


class MemberRole(models.TextChoices):
	OWNER = "owner", "Owner"
	BILLING = "billing", "Billing admin"
	VIEWER = "viewer", "Viewer"
