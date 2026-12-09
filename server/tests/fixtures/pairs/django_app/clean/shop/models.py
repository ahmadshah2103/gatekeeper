"""Scanner fixture: the role choices. The fixture's settings do not install this app, so Django never loads it."""

from django.db import models


class MemberRole(models.TextChoices):
	OWNER = "owner", "Owner"
	BILLING = "billing", "Billing admin"
	VIEWER = "viewer", "Viewer"


class Report(models.Model):
	org_id = models.IntegerField()
	title = models.CharField(max_length=200)

	class Meta:
		app_label = "shop"


class ReportSchedule(models.Model):
	org_id = models.IntegerField()
	cron = models.CharField(max_length=100)

	class Meta:
		app_label = "shop"
