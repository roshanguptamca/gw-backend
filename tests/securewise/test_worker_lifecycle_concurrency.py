from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.db import close_old_connections, connection, transaction
from django.urls import reverse
from django.utils import timezone

import pytest
from rest_framework.test import APIClient

from apps.securewise import lifecycle_views
from apps.securewise.models import (
    SecureWiseExecutionLease,
    SecureWiseOrganization,
    SecureWiseProject,
    SecureWiseScan,
    SecureWiseWorkerLifecycle,
    SecureWiseWorkerProvisioningRequest,
)
from apps.securewise.services.lifecycle_identity import WorkflowIdentity
from apps.securewise.services.worker_lifecycle import (
    LifecycleBlocked,
    begin_idle_drain,
    record_queued_assessment,
    record_submission,
)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="Requires PostgreSQL transaction locking"),
]


def test_submission_racing_idle_drain_cannot_leave_queued_work_blocked(django_user_model):
    user = django_user_model.objects.create_user(username="lifecycle-race")
    organization = SecureWiseOrganization.objects.create(name="Race", slug="race", owner=user)
    project = SecureWiseProject.objects.create(name="Race", slug="race", organization=organization, created_by=user)
    scan = SecureWiseScan.objects.create(
        organization=organization, project=project, scan_type="sast", status="pending", triggered_by=user
    )
    instance_id = "i-" + "a" * 17
    SecureWiseWorkerLifecycle.objects.create(
        key="global",
        state="running",
        instance_id=instance_id,
        idle_since=timezone.now() - timedelta(hours=2),
    )
    SecureWiseExecutionLease.objects.create(key="global")
    barrier = Barrier(2, timeout=10)

    def submit():
        close_old_connections()
        try:
            barrier.wait()
            with transaction.atomic():
                record_submission()
                SecureWiseScan.objects.filter(pk=scan.pk).update(status="queued")
                record_queued_assessment()
        finally:
            close_old_connections()

    def drain():
        close_old_connections()
        try:
            barrier.wait()
            try:
                begin_idle_drain(instance_id)
            except LifecycleBlocked:
                return
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(submit), executor.submit(drain)]
        for future in futures:
            future.result(timeout=20)

    scan.refresh_from_db()
    lifecycle = SecureWiseWorkerLifecycle.objects.get(key="global")
    lease = SecureWiseExecutionLease.objects.get(key="global")
    assert scan.status == "queued"
    assert lifecycle.state == "running"
    assert lifecycle.idle_since is None
    assert not lease.maintenance_mode
    assert SecureWiseWorkerProvisioningRequest.objects.count() == 1


def test_concurrent_queue_submissions_share_one_provisioning_request(django_user_model):
    user = django_user_model.objects.create_user(username="provisioning-race")
    organization = SecureWiseOrganization.objects.create(name="Provisioning", slug="provisioning", owner=user)
    project = SecureWiseProject.objects.create(
        name="Provisioning", slug="provisioning", organization=organization, created_by=user
    )
    SecureWiseExecutionLease.objects.create(key="global")
    SecureWiseWorkerLifecycle.objects.create(key="global")
    barrier = Barrier(2, timeout=10)

    def submit():
        close_old_connections()
        try:
            barrier.wait()
            with transaction.atomic():
                record_submission()
                SecureWiseScan.objects.create(
                    organization_id=organization.pk,
                    project_id=project.pk,
                    scan_type="sast",
                    status="queued",
                    triggered_by_id=user.pk,
                )
                record_queued_assessment()
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(submit), executor.submit(submit)]
        for future in futures:
            future.result(timeout=20)

    assert SecureWiseScan.objects.filter(status="queued").count() == 2
    assert SecureWiseWorkerProvisioningRequest.objects.count() == 1


@pytest.mark.parametrize("same_token", [True, False])
def test_concurrent_workflow_deployments_are_fenced(monkeypatch, same_token):
    instance_id = "i-" + "a" * 17
    SecureWiseExecutionLease.objects.create(key="global")
    SecureWiseWorkerLifecycle.objects.create(key="global", instance_id=instance_id, state="running")
    monkeypatch.setattr(
        lifecycle_views,
        "verify_workflow_token",
        lambda token: WorkflowIdentity(
            jti=token,
            expires_at=timezone.now() + timedelta(minutes=5),
            run_id="101",
            run_attempt="1",
            check_run_id="201",
        ),
    )
    barrier = Barrier(2, timeout=10)

    def begin(token):
        close_old_connections()
        try:
            barrier.wait()
            return (
                APIClient()
                .post(
                    reverse("sw-worker-lifecycle-workflow"),
                    {"action": "begin_deployment", "instance_id": instance_id},
                    format="json",
                    HTTP_AUTHORIZATION=f"Bearer {token}",
                )
                .status_code
            )
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(begin, "token-1"), executor.submit(begin, "token-1" if same_token else "token-2")]
        assert sorted(future.result(timeout=20) for future in futures) == [200, 409]


def test_concurrent_reconciliation_cannot_reuse_an_aws_token(monkeypatch):
    monkeypatch.setattr(
        lifecycle_views,
        "verify_workflow_token",
        lambda token, **kwargs: WorkflowIdentity(
            jti=token,
            expires_at=timezone.now() + timedelta(minutes=5),
            run_id="101",
            run_attempt="1",
            check_run_id="201",
        ),
    )
    monkeypatch.setattr(lifecycle_views, "assume_inventory_session", lambda token, identity: object())
    monkeypatch.setattr(lifecycle_views, "reconcile_known_termination", lambda session: "termination_unknown")
    barrier = Barrier(2, timeout=10)

    def reconcile(token):
        close_old_connections()
        try:
            barrier.wait()
            return (
                APIClient()
                .post(
                    reverse("sw-worker-lifecycle-workflow"),
                    {"action": "reconcile_termination"},
                    format="json",
                    HTTP_AUTHORIZATION=f"Bearer {token}",
                    HTTP_X_SECUREWISE_AWS_OIDC_TOKEN="shared-aws-token",
                )
                .status_code
            )
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(reconcile, "token-1"), executor.submit(reconcile, "token-2")]
        assert sorted(future.result(timeout=20) for future in futures) == [200, 409]
