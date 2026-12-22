import json
from types import SimpleNamespace

import pytest
from botocore import UNSIGNED
from botocore.exceptions import ClientError

from apps.securewise.services import worker_aws_session
from apps.securewise.services.worker_ec2_inventory import WorkerInventoryError


@pytest.fixture
def identity():
    return SimpleNamespace(run_id="123", run_attempt="1")


def sts_response():
    return {
        "AssumedRoleUser": {
            "Arn": "arn:aws:sts::825834484046:assumed-role/SecureWiseGitHubDeployment/securewise-123-1",
        },
        "SubjectFromWebIdentityToken": "repo:roshanguptamca/gw-backend:environment:Production",
        "Audience": "sts.amazonaws.com",
        "Credentials": {
            "AccessKeyId": "example-access-key",
            "SecretAccessKey": "example-secret-key",
            "SessionToken": "example-session-token",
        },
    }


def test_existing_role_is_assumed_with_read_only_session_policy(identity, monkeypatch):
    calls = {}

    def assume(**kwargs):
        calls["assume"] = kwargs
        return sts_response()

    def client(name, **kwargs):
        calls["client"] = (name, kwargs)
        return SimpleNamespace(assume_role_with_web_identity=assume)

    fake_session = SimpleNamespace(client=lambda *args, **kwargs: (args, kwargs))
    monkeypatch.setattr(worker_aws_session.boto3, "client", client)
    monkeypatch.setattr(worker_aws_session.boto3, "Session", lambda **kwargs: fake_session)
    session = worker_aws_session.assume_inventory_session("short-lived-oidc-token", identity)
    assert calls["client"][0] == "sts"
    assert calls["client"][1]["region_name"] == "eu-central-1"
    assert calls["client"][1]["config"].signature_version is UNSIGNED
    assert calls["assume"]["RoleArn"] == worker_aws_session.ROLE_ARN
    policy = json.loads(calls["assume"]["Policy"])
    assert policy["Statement"][0]["Action"] == ["ec2:DescribeInstances"]
    assert policy["Statement"][0]["Condition"]["StringEquals"]["aws:RequestedRegion"] == "eu-central-1"
    assert session.client("ec2", region_name="eu-central-1")[0] == ("ec2",)
    with pytest.raises(WorkerInventoryError):
        session.client("ssm", region_name="eu-central-1")


@pytest.mark.parametrize("field", ["AssumedRoleUser", "SubjectFromWebIdentityToken", "Audience", "Credentials"])
def test_wrong_or_incomplete_aws_identity_fails_closed(identity, monkeypatch, field):
    response = sts_response()
    del response[field]
    monkeypatch.setattr(
        worker_aws_session.boto3,
        "client",
        lambda *args, **kwargs: SimpleNamespace(assume_role_with_web_identity=lambda **kwargs: response),
    )
    with pytest.raises(WorkerInventoryError):
        worker_aws_session.assume_inventory_session("oidc", identity)


def test_sts_failure_does_not_expose_sensitive_error(identity, monkeypatch):
    def denied(**kwargs):
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "synthetic-secret"}}, "AssumeRole")

    monkeypatch.setattr(
        worker_aws_session.boto3,
        "client",
        lambda *args, **kwargs: SimpleNamespace(assume_role_with_web_identity=denied),
    )
    with pytest.raises(WorkerInventoryError) as exc:
        worker_aws_session.assume_inventory_session("oidc", identity)
    assert "synthetic-secret" not in str(exc.value)
