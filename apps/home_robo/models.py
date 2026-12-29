import uuid

from django.conf import settings
from django.db import models


class Device(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="robo_devices")
    name = models.CharField(max_length=80)
    capabilities = models.JSONField(default=list)
    token_digest = models.CharField(max_length=64, unique=True)
    enabled = models.BooleanField(default=True)
    last_seen = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class Command(models.Model):
    class State(models.TextChoices):
        QUEUED = "queued"
        CLAIMED = "claimed"
        SUCCEEDED = "succeeded"
        FAILED = "failed"
        EXPIRED = "expired"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name="commands")
    request_id = models.UUIDField()
    action = models.CharField(max_length=48)
    parameters = models.JSONField(default=dict)
    ttl_ms = models.PositiveIntegerField()
    state = models.CharField(max_length=12, choices=State.choices, default=State.QUEUED)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["device", "request_id"], name="robo_unique_request"),
        ]
        indexes = [models.Index(fields=["device", "state", "created_at"], name="robo_command_queue_idx")]
