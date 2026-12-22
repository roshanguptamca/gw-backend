import time
import uuid
from types import SimpleNamespace

from django.urls import reverse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt import PyJWKClientError
from rest_framework.test import APIClient

from apps.securewise import lifecycle_views
from apps.securewise.models import SecureWiseExecutionLease, SecureWiseLifecycleOperation, SecureWiseWorkerLifecycle
from apps.securewise.services import lifecycle_identity
from apps.securewise.services.worker_ec2_inventory import TAGS, WorkerInventoryError

pytestmark = pytest.mark.django_db

INSTANCE_ID = "i-" + "a" * 17


@pytest.fixture(scope="module")
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def issue_token(signing_key, monkeypatch):
    monkeypatch.setattr(
        lifecycle_identity._KEYS,
        "get_signing_key_from_jwt",
        lambda token: SimpleNamespace(key=signing_key.public_key()),
    )

    def issue(**overrides):
        now = int(time.time())
        claims = {
            "iss": lifecycle_identity.ISSUER,
            "aud": lifecycle_identity.AUDIENCE,
            "sub": "repo:roshanguptamca/gw-backend:environment:Production",
            "iat": now,
            "nbf": now,
            "exp": now + 300,
            "jti": str(uuid.uuid4()),
            "repository": "roshanguptamca/gw-backend",
            "repository_id": "1150020639",
            "workflow_ref": (
                "roshanguptamca/gw-backend/.github/workflows/securewise-worker-deployment.yml@refs/heads/main"
            ),
            "environment": "Production",
            "ref": "refs/heads/main",
            "event_name": "workflow_dispatch",
            "run_id": "101",
            "run_attempt": "1",
            "check_run_id": "201",
        }
        claims.update(overrides)
        return jwt.encode(claims, signing_key, algorithm="RS256")

    return issue


def call(token, body, aws_token=None):
    return APIClient().post(
        reverse("sw-worker-lifecycle-workflow"),
        body,
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {token}",
        **({"HTTP_X_SECUREWISE_AWS_OIDC_TOKEN": aws_token} if aws_token else {}),
    )


@pytest.mark.parametrize(
    ("claim", "value"),
    [
        ("repository", "someone/else"),
        ("repository_id", "1"),
        ("workflow_ref", "roshanguptamca/gw-backend/.github/workflows/other.yml@refs/heads/main"),
        ("environment", "staging"),
        ("ref", "refs/heads/feature"),
        ("sub", "repo:roshanguptamca/gw-backend:ref:refs/heads/main"),
        ("aud", "sts.amazonaws.com"),
        ("event_name", "pull_request"),
        ("run_id", "0"),
    ],
)
def test_wrong_workflow_identity_is_rejected(issue_token, claim, value):
    response = call(issue_token(**{claim: value}), {"action": "status"})
    assert response.status_code == 401
    assert not SecureWiseExecutionLease.objects.exists()


def test_missing_invalid_expired_and_unavailable_identity_fail_closed(issue_token, monkeypatch):
    assert APIClient().post(reverse("sw-worker-lifecycle-workflow"), {}, format="json").status_code == 401
    assert call("invalid", {"action": "status"}).status_code == 401
    assert call(issue_token(exp=int(time.time()) - 1), {"action": "status"}).status_code == 401
    monkeypatch.setattr(
        lifecycle_identity._KEYS,
        "get_signing_key_from_jwt",
        lambda token: (_ for _ in ()).throw(PyJWKClientError("unavailable")),
    )
    assert call(issue_token(), {"action": "status"}).status_code == 503


def test_oidc_identity_is_single_use_even_after_a_rejected_operation(issue_token):
    token = issue_token()
    assert call(token, {"action": "invalid"}).status_code == 409
    assert call(token, {"action": "status"}).status_code == 409
    assert call(issue_token(), {"action": "status"}).status_code == 200


def test_deployment_operation_is_owned_and_fenced(issue_token):
    lifecycle = SecureWiseWorkerLifecycle.objects.create(key="global", instance_id=INSTANCE_ID, state="running")
    SecureWiseExecutionLease.objects.create(key="global")
    response = call(issue_token(), {"action": "begin_deployment", "instance_id": INSTANCE_ID})
    assert response.status_code == 200
    operation_id = response.data["operation_id"]
    fencing_token = response.data["fencing_token"]
    assert response["Cache-Control"] == "no-store"
    lifecycle.refresh_from_db()
    assert lifecycle.deployment_token == fencing_token
    assert call(issue_token(), {"action": "begin_deployment", "instance_id": INSTANCE_ID}).status_code == 409

    finish = {"action": "finish_deployment", "operation_id": operation_id, "fencing_token": fencing_token}
    assert call(issue_token(run_id="102"), finish).status_code == 409
    assert call(issue_token(run_attempt="2"), finish).status_code == 409
    assert call(issue_token(), {**finish, "fencing_token": "0" * 64}).status_code == 409
    assert call(issue_token(), finish).status_code == 200
    assert call(issue_token(), finish).status_code == 409
    lifecycle.refresh_from_db()
    assert lifecycle.deployment_token == ""
    assert SecureWiseLifecycleOperation.objects.get(pk=operation_id).state == "completed"


def test_deployment_rejects_stale_instance_and_does_not_clear_lease(issue_token):
    lifecycle = SecureWiseWorkerLifecycle.objects.create(key="global", instance_id=INSTANCE_ID, state="draining")
    lease = SecureWiseExecutionLease.objects.create(key="global", maintenance_mode=True, job_id="active")
    assert call(issue_token(), {"action": "begin_deployment", "instance_id": INSTANCE_ID}).status_code == 409
    lifecycle.refresh_from_db()
    lease.refresh_from_db()
    assert lifecycle.state == "draining"
    assert lease.maintenance_mode and lease.job_id == "active"


def test_reconciliation_requires_two_tokens_from_the_same_workflow_job(issue_token, monkeypatch):
    observed = []
    session = object()
    monkeypatch.setattr(lifecycle_views, "assume_inventory_session", lambda token, identity: session)
    monkeypatch.setattr(
        lifecycle_views, "reconcile_known_termination", lambda value: observed.append(value) or "terminated"
    )
    body = {"action": "reconcile_termination"}
    assert call(issue_token(check_run_id=None), {"action": "status"}).status_code == 200
    assert call(issue_token(), body).status_code == 401
    assert call(issue_token(check_run_id=None), body, issue_token(aud="sts.amazonaws.com")).status_code == 401
    assert call(issue_token(), body, issue_token()).status_code == 401
    assert call(issue_token(), body, issue_token(aud="sts.amazonaws.com", run_id="102")).status_code == 401
    assert call(issue_token(), body, issue_token(aud="sts.amazonaws.com", run_attempt="2")).status_code == 401
    assert call(issue_token(), body, issue_token(aud="sts.amazonaws.com", check_run_id="202")).status_code == 401
    assert not observed
    token = issue_token()
    aws_token = issue_token(aud="sts.amazonaws.com")
    response = call(token, body, aws_token)
    assert response.status_code == 200 and response.data == {"state": "terminated"}
    assert observed == [session]
    fresh_token = issue_token()
    assert call(fresh_token, body, aws_token).status_code == 409
    assert call(fresh_token, {"action": "status"}).status_code == 409
    assert call(token, body, issue_token(aud="sts.amazonaws.com")).status_code == 409


def test_failed_aws_inventory_fails_closed_and_consumes_both_tokens(issue_token, monkeypatch):
    def unavailable(*args):
        raise WorkerInventoryError("synthetic-secret")

    monkeypatch.setattr(lifecycle_views, "assume_inventory_session", unavailable)
    lifecycle = SecureWiseWorkerLifecycle.objects.create(key="global", instance_id=INSTANCE_ID, state="running")
    lease = SecureWiseExecutionLease.objects.create(
        key="global", job_id="active-job", worker_id="old-worker", fencing_token="active-fence"
    )
    token = issue_token()
    aws_token = issue_token(aud="sts.amazonaws.com")
    body = {"action": "reconcile_termination"}
    response = call(token, body, aws_token)
    assert response.status_code == 503
    assert "synthetic-secret" not in str(response.data)
    lifecycle.refresh_from_db()
    lease.refresh_from_db()
    assert lifecycle.state == "termination_unknown" and lease.maintenance_mode
    assert (lease.job_id, lease.worker_id, lease.fencing_token) == ("active-job", "old-worker", "active-fence")
    assert call(issue_token(), body, aws_token).status_code == 409
    assert call(token, {"action": "status"}).status_code == 409


def test_reconciliation_checks_aws_and_preserves_a_live_execution_lease(issue_token, monkeypatch):
    lifecycle = SecureWiseWorkerLifecycle.objects.create(key="global", instance_id=INSTANCE_ID, state="running")
    lease = SecureWiseExecutionLease.objects.create(
        key="global", job_id="active-job", worker_id="old-worker", fencing_token="active-fence"
    )
    instance = {
        "InstanceId": INSTANCE_ID,
        "State": {"Name": "terminated"},
        "Tags": [{"Key": key, "Value": value} for key, value in TAGS.items()],
        "LaunchTemplate": {"LaunchTemplateId": "lt-084263eca0ebfea92", "Version": "4"},
    }
    ec2 = SimpleNamespace(
        meta=SimpleNamespace(region_name="eu-central-1"),
        get_paginator=lambda name: SimpleNamespace(paginate=lambda **kwargs: [{"Reservations": []}]),
        describe_instances=lambda **kwargs: {"Reservations": [{"Instances": [instance]}]},
    )
    sts = SimpleNamespace(get_caller_identity=lambda: {"Account": "825834484046"})
    session = SimpleNamespace(client=lambda name, **kwargs: ec2 if name == "ec2" else sts)
    monkeypatch.setattr(lifecycle_views, "assume_inventory_session", lambda token, identity: session)
    response = call(issue_token(), {"action": "reconcile_termination"}, issue_token(aud="sts.amazonaws.com"))
    assert response.status_code == 200 and response.data["state"] == "termination_unknown"
    lifecycle.refresh_from_db()
    lease.refresh_from_db()
    assert lifecycle.state == "termination_unknown"
    assert lease.maintenance_mode
    assert (lease.job_id, lease.worker_id, lease.fencing_token) == ("active-job", "old-worker", "active-fence")
