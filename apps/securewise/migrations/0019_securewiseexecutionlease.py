from django.db import migrations, models


def create_global_lease(apps, schema_editor):
    lease_model = apps.get_model("securewise", "SecureWiseExecutionLease")
    lease_model.objects.using(schema_editor.connection.alias).get_or_create(key="global")


def remove_empty_global_lease(apps, schema_editor):
    lease_model = apps.get_model("securewise", "SecureWiseExecutionLease")
    lease_model.objects.using(schema_editor.connection.alias).filter(key="global", job_id="").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("securewise", "0018_worker_active_job_lease"),
    ]

    operations = [
        migrations.CreateModel(
            name="SecureWiseExecutionLease",
            fields=[
                ("key", models.CharField(default="global", max_length=20, primary_key=True, serialize=False)),
                ("job_id", models.CharField(blank=True, max_length=64)),
                ("job_type", models.CharField(blank=True, max_length=20)),
                ("worker_id", models.CharField(blank=True, max_length=200)),
                ("fencing_token", models.CharField(blank=True, max_length=64)),
                ("acquired_at", models.DateTimeField(blank=True, null=True)),
                ("heartbeat_at", models.DateTimeField(blank=True, null=True)),
                ("maintenance_mode", models.BooleanField(default=False)),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("key", "global")),
                        name="sw_execution_lease_global_singleton",
                    ),
                ],
            },
        ),
        migrations.RunPython(create_global_lease, remove_empty_global_lease),
    ]
