"""Fail-closed EC2 inventory for the single SecureWise worker.

Inventory does not authorize provisioning, lease release, or termination.
"""

import re
from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from botocore.exceptions import BotoCoreError, ClientError

from apps.securewise.models import SecureWiseAssessmentRuntime, SecureWiseWorkerLifecycle, SecureWiseWorkerRegistration
from apps.securewise.services.worker_lifecycle import LifecycleBlocked, _lock_state

ACCOUNT_ID = "825834484046"
REGION = "eu-central-1"
LAUNCH_TEMPLATE_ID = "lt-084263eca0ebfea92"
KNOWN_TEMPLATE_VERSIONS = {"4", "5"}
TAGS = {
    "Project": "SecureWise",
    "Environment": "production",
    "Name": "securewise-prod-worker-01",
}
LIVE_STATES = {"pending", "running", "stopping", "stopped", "shutting-down"}


class WorkerInventoryError(RuntimeError):
    """AWS worker ownership or state could not be verified."""


@dataclass(frozen=True)
class WorkerInventory:
    instance_id: str
    state: str


def _instances(pages):
    result = []
    for page in pages:
        for reservation in page["Reservations"]:
            result.extend(reservation["Instances"])
    return result


def _verified(instance, allowed_states):
    instance_id = instance["InstanceId"]
    state = instance["State"]["Name"]
    tags = instance.get("Tags", [])
    tag_values = {tag["Key"]: tag["Value"] for tag in tags}
    template = instance.get("LaunchTemplate", {})
    if (
        not re.fullmatch(r"i-[0-9a-f]{8}(?:[0-9a-f]{9})?", instance_id)
        or state not in allowed_states
        or len(tag_values) != len(tags)
        or any(tag_values.get(key) != value for key, value in TAGS.items())
        or not isinstance(template, dict)
        or template.get("LaunchTemplateId") != LAUNCH_TEMPLATE_ID
        or template.get("Version") not in KNOWN_TEMPLATE_VERSIONS
        or template.get("LaunchTemplateName", "securewise-prod-worker-draft") != "securewise-prod-worker-draft"
    ):
        raise WorkerInventoryError("EC2 worker identity or ownership could not be verified.")
    return WorkerInventory(instance_id=instance_id, state=state)


def inspect_worker_inventory(session, previous_instance_id=""):
    """Read AWS state without treating missing or expired records as termination."""
    if previous_instance_id and not re.fullmatch(r"i-[0-9a-f]{8}(?:[0-9a-f]{9})?", previous_instance_id):
        raise WorkerInventoryError("The previous worker instance ID is invalid.")
    try:
        ec2 = session.client("ec2", region_name=REGION)
        sts = session.client("sts", region_name=REGION)
        if ec2.meta.region_name != REGION or sts.get_caller_identity()["Account"] != ACCOUNT_ID:
            raise WorkerInventoryError("AWS account or region does not match the production worker.")
        filters = [{"Name": f"tag:{key}", "Values": [value]} for key, value in TAGS.items()]
        filters.append({"Name": "instance-state-name", "Values": sorted(LIVE_STATES)})
        paginator = ec2.get_paginator("describe_instances")
        live = [_verified(instance, LIVE_STATES) for instance in _instances(paginator.paginate(Filters=filters))]
        if len(live) > 1:
            raise WorkerInventoryError("Multiple tagged worker instances require administrator intervention.")
        if previous_instance_id:
            previous = _instances([ec2.describe_instances(InstanceIds=[previous_instance_id])])
            if len(previous) != 1:
                raise WorkerInventoryError("The previous worker's state could not be verified.")
            observed = _verified(previous[0], LIVE_STATES | {"terminated"})
            if observed.instance_id != previous_instance_id or (live and live[0] != observed):
                raise WorkerInventoryError("EC2 inventory disagrees with the recorded worker.")
            if observed.state in LIVE_STATES and not live:
                raise WorkerInventoryError("The tagged worker was not found consistently.")
            return observed
        return live[0] if live else WorkerInventory(instance_id="", state="absent_unverified")
    except (BotoCoreError, ClientError, KeyError, TypeError, ValueError):
        raise WorkerInventoryError("AWS worker inventory could not be verified.") from None


def cordon_uncertain_inventory():
    """Block claims without releasing a lease when a recorded worker cannot be verified."""
    with transaction.atomic():
        lease, lifecycle = _lock_state()
        if lifecycle.instance_id and lifecycle.state in {"running", "draining", "terminating", "termination_unknown"}:
            lifecycle.state = "termination_unknown"
            lifecycle.save(update_fields=("state", "updated_at"))
            lease.maintenance_mode = True
            lease.save(update_fields=("maintenance_mode",))


def reconcile_known_termination(session):
    """Reconcile a recorded EC2 shutdown without releasing the global lease."""
    snapshot = (
        SecureWiseWorkerLifecycle.objects.filter(key="global")
        .values("state", "instance_id", "transition_token", "deployment_token")
        .first()
    )
    if (
        snapshot is None
        or snapshot["state"] not in {"running", "draining", "terminating", "termination_unknown"}
        or not snapshot["instance_id"]
    ):
        raise LifecycleBlocked("A recorded worker shutdown cannot be reconciled.")
    observed = inspect_worker_inventory(session, snapshot["instance_id"])
    if observed.state not in {"shutting-down", "terminated"}:
        raise LifecycleBlocked("EC2 has not confirmed that the recorded worker is shutting down.")
    with transaction.atomic():
        lease, lifecycle = _lock_state()
        if any(getattr(lifecycle, field) != value for field, value in snapshot.items()):
            raise LifecycleBlocked("Worker lifecycle changed during EC2 reconciliation.")
        lifecycle.state = "termination_unknown"
        lease.maintenance_mode = True
        if (
            observed.state == "terminated"
            and not lease.job_id
            and not lifecycle.deployment_token
            and not SecureWiseAssessmentRuntime.objects.exclude(status="completed").exists()
            and not SecureWiseWorkerRegistration.objects.filter(active_job_id__gt="").exists()
            and not SecureWiseWorkerRegistration.objects.filter(
                status__in=("online", "draining"),
                last_seen_at__gte=timezone.now() - timedelta(seconds=45),
            ).exists()
        ):
            lifecycle.state = "terminated"
        lifecycle.save(update_fields=("state", "updated_at"))
        lease.save(update_fields=("maintenance_mode",))
        return lifecycle.state
