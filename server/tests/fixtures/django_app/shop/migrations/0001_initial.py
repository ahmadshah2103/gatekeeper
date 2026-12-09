"""Scanner fixture: a migration that turns on trigram search."""

from django.contrib.postgres.operations import TrigramExtension
from django.db import migrations


class Migration(migrations.Migration):
	operations = (TrigramExtension(),)
