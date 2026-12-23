from types import SimpleNamespace

from django.utils import timezone

import pytest
from botocore.exceptions import ClientError

from apps.securewise.models import SecureWiseExecutionLease, SecureWiseWorkerLifecycle, SecureWiseWorkerRegistration
from apps.securewise.services import worker_ec2_inventory as inventory
from apps.securewise.services.worker_lifecycle import LifecycleBlocked

INSTANCE_ID = "i-" + "a" * 17
OTHER_ID = "i-" + "b" * 17


def instance(instance_id=INSTANCE_ID, state="running"):
    return {
        "InstanceId": instance_id,
        "State": {"Name": state},
        "Tags": [{"Key": key, "Value": value} for key, value in inventory.TAGS.items()],
        "LaunchTemplate": {
            "LaunchTemplateId": inventory.LAUNCH_TEMPLATE_ID,
            "LaunchTemplateName": "securewise-prod-worker-draft",
            "Version": "4",
        },
    }


def page(*instances):
    return {"Reservations": [{"Instances": list(instances)}]}


class FakeEC2:
    def __init__(self, pages=(), previous=None):
        self.meta = SimpleNamespace(region_name=inventory.REGION)
        self.pages = pages
        self.previous = previous
        self.filters = None

    def get_paginator(self, operation):
        assert operation == "describe_instances"
        return self

    def paginate(self, *, Filters):
        self.filters = Filters
        return self.pages

    def describe_instances(self, *, InstanceIds):
        assert InstanceIds == [INSTANCE_ID]
        if isinstance(self.previous, Exception):
            raise self.previous
        return page(*self.previous)


class FakeSession:
    def __init__(self, ec2, account=inventory.ACCOUNT_ID):
        self.ec2 = ec2
        self.sts = SimpleNamespace(get_caller_identity=lambda: {"Account": account})

    def client(self, name, *, region_name):
        assert region_name == inventory.REGION
        return self.ec2 if name == "ec2" else self.sts


def test_absent_instance_is_not_confirmed_terminated():
    observed = inventory.inspect_worker_inventory(FakeSession(FakeEC2()))
    assert observed.state == "absent_unverified"


def test_existing_running_worker_is_discovered():
    ec2 = FakeEC2(pages=[page(instance())])
    assert inventory.inspect_worker_inventory(FakeSession(ec2)) == inventory.WorkerInventory(INSTANCE_ID, "running")
    assert {"Name": "instance-state-name", "Values": sorted(inventory.LIVE_STATES)} in ec2.filters
    for key, value in inventory.TAGS.items():
        assert {"Name": f"tag:{key}", "Values": [value]} in ec2.filters


def test_termination_requires_explicit_prior_instance_status():
    ec2 = FakeEC2(previous=[instance(state="terminated")])
    observed = inventory.inspect_worker_inventory(FakeSession(ec2), INSTANCE_ID)
    assert observed == inventory.WorkerInventory(INSTANCE_ID, "terminated")


def test_shutting_down_is_not_terminated():
    current = instance(state="shutting-down")
    ec2 = FakeEC2(pages=[page(current)], previous=[current])
    assert inventory.inspect_worker_inventory(FakeSession(ec2), INSTANCE_ID).state == "shutting-down"


def test_multiple_workers_across_pages_fail_closed():
    ec2 = FakeEC2(pages=[page(instance()), page(instance(OTHER_ID))])
    with pytest.raises(inventory.WorkerInventoryError, match="Multiple"):
        inventory.inspect_worker_inventory(FakeSession(ec2))


def test_new_worker_during_previous_termination_is_rejected():
    ec2 = FakeEC2(pages=[page(instance(OTHER_ID))], previous=[instance(state="terminated")])
    with pytest.raises(inventory.WorkerInventoryError):
        inventory.inspect_worker_inventory(FakeSession(ec2), INSTANCE_ID)


@pytest.mark.parametrize("previous", [[], [instance(state="running")]])
def test_missing_or_inconsistent_previous_worker_fails_closed(previous):
    with pytest.raises(inventory.WorkerInventoryError):
        inventory.inspect_worker_inventory(FakeSession(FakeEC2(previous=previous)), INSTANCE_ID)


def test_aws_not_found_does_not_confirm_termination_or_expose_error():
    error = ClientError({"Error": {"Code": "InvalidInstanceID.NotFound", "Message": "synthetic-secret"}}, "Describe")
    with pytest.raises(inventory.WorkerInventoryError) as exc:
        inventory.inspect_worker_inventory(FakeSession(FakeEC2(previous=error)), INSTANCE_ID)
    assert "synthetic-secret" not in str(exc.value)


def test_wrong_account_and_invalid_tags_fail_closed():
    with pytest.raises(inventory.WorkerInventoryError, match="account"):
        inventory.inspect_worker_inventory(FakeSession(FakeEC2(), account="0"))
    untrusted = instance()
    untrusted["Tags"] = []
    with pytest.raises(inventory.WorkerInventoryError):
        inventory.inspect_worker_inventory(FakeSession(FakeEC2(pages=[page(untrusted)])))


@pytest.mark.parametrize(
    "template",
    [
        {},
        {"LaunchTemplateId": "lt-" + "0" * 17, "Version": "4"},
        {"LaunchTemplateId": inventory.LAUNCH_TEMPLATE_ID, "Version": "6"},
        {"LaunchTemplateId": inventory.LAUNCH_TEMPLATE_ID, "Version": "4", "LaunchTemplateName": "other"},
    ],
)
def test_unverified_launch_template_fails_closed(template):
    untrusted = instance()
    untrusted["LaunchTemplate"] = template
    with pytest.raises(inventory.WorkerInventoryError):
        inventory.inspect_worker_inventory(FakeSession(FakeEC2(pages=[page(untrusted)])))


def test_version_five_is_identified_without_approving_its_bootstrap():
    current = instance()
    current["LaunchTemplate"]["Version"] = "5"
    assert inventory.inspect_worker_inventory(FakeSession(FakeEC2(pages=[page(current)]))).instance_id == INSTANCE_ID


@pytest.mark.django_db
def test_confirmed_termination_cordons_claims_without_releasing_lease():
    lifecycle = SecureWiseWorkerLifecycle.objects.create(
        key="global", instance_id=INSTANCE_ID, state="terminating", transition_token="transition"
    )
    lease = SecureWiseExecutionLease.objects.create(key="global", maintenance_mode=True)
    session = FakeSession(FakeEC2(previous=[instance(state="terminated")]))
    assert inventory.reconcile_known_termination(session) == "terminated"
    lifecycle.refresh_from_db()
    lease.refresh_from_db()
    assert lifecycle.state == "terminated"
    assert lease.maintenance_mode


@pytest.mark.django_db
def test_terminated_instance_does_not_release_an_active_fenced_lease():
    lifecycle = SecureWiseWorkerLifecycle.objects.create(key="global", instance_id=INSTANCE_ID, state="running")
    lease = SecureWiseExecutionLease.objects.create(
        key="global", job_id="job", job_type="scan", worker_id="old-worker", fencing_token="old-fence"
    )
    session = FakeSession(FakeEC2(previous=[instance(state="terminated")]))
    assert inventory.reconcile_known_termination(session) == "termination_unknown"
    lifecycle.refresh_from_db()
    lease.refresh_from_db()
    assert lifecycle.state == "termination_unknown"
    assert lease.maintenance_mode
    assert (lease.job_id, lease.worker_id, lease.fencing_token) == ("job", "old-worker", "old-fence")


@pytest.mark.django_db
def test_unexpected_spot_shutdown_blocks_claims():
    lifecycle = SecureWiseWorkerLifecycle.objects.create(key="global", instance_id=INSTANCE_ID, state="running")
    SecureWiseExecutionLease.objects.create(key="global")
    current = instance(state="shutting-down")
    session = FakeSession(FakeEC2(pages=[page(current)], previous=[current]))
    assert inventory.reconcile_known_termination(session) == "termination_unknown"
    lifecycle.refresh_from_db()
    assert lifecycle.state == "termination_unknown"
    assert SecureWiseExecutionLease.objects.get(key="global").maintenance_mode


@pytest.mark.django_db
def test_fresh_worker_blocks_termination_confirmation():
    SecureWiseWorkerLifecycle.objects.create(key="global", instance_id=INSTANCE_ID, state="terminating")
    SecureWiseExecutionLease.objects.create(key="global", maintenance_mode=True)
    SecureWiseWorkerRegistration.objects.create(worker_id="live-worker", status="online", last_seen_at=timezone.now())
    session = FakeSession(FakeEC2(previous=[instance(state="terminated")]))
    assert inventory.reconcile_known_termination(session) == "termination_unknown"


@pytest.mark.django_db
def test_changed_lifecycle_rejects_stale_aws_observation(monkeypatch):
    lifecycle = SecureWiseWorkerLifecycle.objects.create(key="global", instance_id=INSTANCE_ID, state="draining")
    SecureWiseExecutionLease.objects.create(key="global", maintenance_mode=True)

    def observe(*args):
        SecureWiseWorkerLifecycle.objects.filter(pk=lifecycle.pk).update(state="running")
        return inventory.WorkerInventory(INSTANCE_ID, "terminated")

    monkeypatch.setattr(inventory, "inspect_worker_inventory", observe)
    with pytest.raises(LifecycleBlocked, match="changed"):
        inventory.reconcile_known_termination(FakeSession(FakeEC2()))
    lifecycle.refresh_from_db()
    assert lifecycle.state == "running"
