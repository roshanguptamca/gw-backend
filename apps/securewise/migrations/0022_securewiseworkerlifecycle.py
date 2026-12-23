from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("securewise", "0021_securewiseassessmentruntime"),
    ]

    operations = [
        migrations.CreateModel(
            name="SecureWiseWorkerLifecycle",
            fields=[
                ("key", models.CharField(default="global", max_length=20, primary_key=True, serialize=False)),
                ("state", models.CharField(default="unknown", max_length=24)),
                ("instance_id", models.CharField(blank=True, max_length=32)),
                ("idle_since", models.DateTimeField(blank=True, null=True)),
                ("transition_token", models.CharField(blank=True, max_length=64)),
                ("deployment_token", models.CharField(blank=True, max_length=64)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("key", "global")),
                        name="sw_worker_lifecycle_global_singleton",
                    )
                ]
            },
        ),
    ]
