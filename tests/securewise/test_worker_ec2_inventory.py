from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from apps.securewise.services import worker_ec2_inventory as inventory

INSTANCE_ID = "i-" + "a" * 17
OTHER_ID = "i-" + "b" * 17


def instance(instance_id=INSTANCE_ID, state="running"):
    return {
        "InstanceId": instance_id,
        "State": {"Name": state},
        "Tags": [{"Key": key, "Value": value} for key, value in inventory.TAGS.items()],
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
