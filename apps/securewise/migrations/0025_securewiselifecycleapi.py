import uuid

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("securewise", "0024_securewiseworkerprovisioningrequest"),
    ]

    operations = [
        migrations.CreateModel(
            name="SecureWiseLifecycleOIDCUse",
            fields=[
                ("digest", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("expires_at", models.DateTimeField(db_index=True)),
            ],
        ),
        migrations.CreateModel(
            name="SecureWiseLifecycleOperation",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("kind", models.CharField(max_length=24)),
                ("state", models.CharField(max_length=24)),
                ("instance_id", models.CharField(max_length=32)),
                ("workflow_run_id", models.CharField(max_length=32)),
                ("workflow_run_attempt", models.CharField(max_length=16)),
                ("fencing_token", models.CharField(max_length=64)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
        ),
    ]
