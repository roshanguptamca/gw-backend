import uuid

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("securewise", "0023_securewiseassessmentidempotency"),
    ]

    operations = [
        migrations.CreateModel(
            name="SecureWiseWorkerProvisioningRequest",
            fields=[
                ("key", models.CharField(default="global", max_length=20, primary_key=True, serialize=False)),
                ("request_id", models.UUIDField(default=uuid.uuid4, editable=False)),
                ("state", models.CharField(default="pending", max_length=20)),
                ("attempts", models.PositiveSmallIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(key="global"),
                        name="sw_worker_provisioning_global_singleton",
                    )
                ]
            },
        ),
    ]
