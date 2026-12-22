from datetime import timedelta

from django.db import DatabaseError, transaction
from django.utils import timezone

import pytest

from apps.securewise.models import (
    SecureWiseExecutionLease,
    SecureWiseOrganization,
    SecureWiseProject,
    SecureWiseScan,
    SecureWiseWorkerLifecycle,
    SecureWiseWorkerProvisioningRequest,
)
from apps.securewise.services.worker import begin_global_queue_drain, resume_global_queue
from apps.securewise.services.worker_lifecycle import (
    LifecycleBlocked,
    WorkerTerminating,
    begin_deployment,
    begin_idle_drain,
    commit_idle_termination,
    finish_deployment,
    idle_timeout_seconds,
    observe_idle,
    record_queued_assessment,
    record_submission,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def worker():
    return SecureWiseWorkerLifecycle.objects.create(
        key="global",
        state="running",
        instance_id="i-" + "a" * 17,
        idle_since=timezone.now() - timedelta(hours=2),
    )


@pytest.fixture
def queued_scan(django_user_model):
    user = django_user_model.objects.create_user(username="lifecycle-owner")
    organization = SecureWiseOrganization.objects.create(name="Lifecycle", slug="lifecycle", owner=user)
    project = SecureWiseProject.objects.create(
        name="Lifecycle", slug="lifecycle", organization=organization, created_by=user
    )
    return SecureWiseScan.objects.create(
        organization=organization, project=project, scan_type="sast", status="queued", triggered_by=user
    )


def test_idle_observation_persists_across_worker_restart(worker):
    original = worker.idle_since
    assert observe_idle(worker.instance_id)
    worker.refresh_from_db()
    assert worker.idle_since == original


def test_queued_work_without_healthy_worker_persists_one_provisioning_request():
    with transaction.atomic():
        record_submission()
        record_queued_assessment()
        request_id = SecureWiseWorkerProvisioningRequest.objects.get().request_id
        record_queued_assessment()
    request = SecureWiseWorkerProvisioningRequest.objects.get()
    assert request.request_id == request_id
    assert request.state == "pending"


def test_provisioning_request_rolls_back_with_submission():
    with pytest.raises(RuntimeError), transaction.atomic():
        record_submission()
        record_queued_assessment()
        raise RuntimeError("abort")
    assert not SecureWiseWorkerProvisioningRequest.objects.exists()


def test_idle_drain_rejects_work_and_requires_elapsed_timeout(worker, monkeypatch):
    monkeypatch.setenv("SECUREWISE_WORKER_IDLE_TIMEOUT_SECONDS", "7201")
    with pytest.raises(LifecycleBlocked, match="timeout"):
        begin_idle_drain(worker.instance_id)
    monkeypatch.setenv("SECUREWISE_WORKER_IDLE_TIMEOUT_SECONDS", "3600")
    token = begin_idle_drain(worker.instance_id)
    lease = SecureWiseExecutionLease.objects.get(key="global")
    worker.refresh_from_db()
    assert lease.maintenance_mode and worker.state == "draining" and worker.transition_token == token


def test_submission_cancels_fenced_idle_drain(worker):
    token = begin_idle_drain(worker.instance_id)
    with transaction.atomic():
        record_submission()
    worker.refresh_from_db()
    assert worker.state == "running"
    assert worker.idle_since is None
    assert not SecureWiseExecutionLease.objects.get(key="global").maintenance_mode
    with pytest.raises(LifecycleBlocked):
        commit_idle_termination(worker.instance_id, token, runtimes_verified=True, deployment_lock_held=True)


def test_committed_termination_rejects_new_work(worker):
    begin_idle_drain(worker.instance_id)
    SecureWiseWorkerLifecycle.objects.filter(pk=worker.pk).update(state="terminating")
    with pytest.raises(WorkerTerminating), transaction.atomic():
        record_submission()
    worker.refresh_from_db()
    assert worker.state == "terminating"
    assert SecureWiseExecutionLease.objects.get(key="global").maintenance_mode


def test_caller_assertions_cannot_authorize_termination(worker):
    token = begin_idle_drain(worker.instance_id)
    with pytest.raises(LifecycleBlocked, match="not implemented"):
        commit_idle_termination(worker.instance_id, token, runtimes_verified=True, deployment_lock_held=True)
    worker.refresh_from_db()
    assert worker.state == "draining"


def test_queued_work_prevents_idle_drain(worker, queued_scan):
    with pytest.raises(LifecycleBlocked, match="not idle"):
        begin_idle_drain(worker.instance_id)
    worker.refresh_from_db()
    assert worker.state == "running"


def test_queued_work_before_commit_prevents_termination(worker, queued_scan):
    queued_scan.status = "pending"
    queued_scan.save(update_fields=("status",))
    token = begin_idle_drain(worker.instance_id)
    queued_scan.status = "queued"
    queued_scan.save(update_fields=("status",))
    with pytest.raises(LifecycleBlocked):
        commit_idle_termination(worker.instance_id, token, runtimes_verified=True, deployment_lock_held=True)
    worker.refresh_from_db()
    assert worker.state == "draining"


def test_database_failure_does_not_authorize_idle_drain(worker, monkeypatch):
    def failed(*args, **kwargs):
        raise DatabaseError("database unavailable")

    monkeypatch.setattr("apps.securewise.services.worker_lifecycle._has_work", failed)
    with pytest.raises(DatabaseError):
        begin_idle_drain(worker.instance_id)
    worker.refresh_from_db()
    assert worker.state == "running"


@pytest.mark.parametrize(
    "state", ["draining", "terminating", "termination_unknown", "terminated", "provisioning", "provisioning_unknown"]
)
def test_legacy_queue_resume_cannot_clear_a_lifecycle_fence(worker, state):
    worker.state = state
    worker.save(update_fields=("state",))
    SecureWiseExecutionLease.objects.create(key="global", maintenance_mode=True)
    with pytest.raises(ValueError, match="lifecycle"):
        resume_global_queue()
    assert SecureWiseExecutionLease.objects.get(key="global").maintenance_mode


def test_deployment_drain_cannot_take_over_an_idle_drain(worker):
    token = begin_idle_drain(worker.instance_id)
    with pytest.raises(ValueError, match="lifecycle"):
        begin_global_queue_drain(timeout_seconds=1)
    worker.refresh_from_db()
    assert worker.transition_token == token
    assert SecureWiseExecutionLease.objects.get(key="global").maintenance_mode


def test_legacy_queue_resume_cannot_clear_a_deployment_fence(worker):
    begin_deployment(worker.instance_id)
    SecureWiseExecutionLease.objects.filter(key="global").update(maintenance_mode=True)
    with pytest.raises(ValueError, match="lifecycle"):
        resume_global_queue()
    assert SecureWiseExecutionLease.objects.get(key="global").maintenance_mode


@pytest.mark.parametrize(("runtimes_verified", "deployment_lock_held"), [(False, True), (True, False)])
def test_shutdown_fails_closed_when_host_checks_fail(worker, runtimes_verified, deployment_lock_held):
    token = begin_idle_drain(worker.instance_id)
    with pytest.raises(LifecycleBlocked):
        commit_idle_termination(
            worker.instance_id, token, runtimes_verified=runtimes_verified, deployment_lock_held=deployment_lock_held
        )
    worker.refresh_from_db()
    assert worker.state == "draining"


def test_deployment_fence_resets_idle_and_blocks_shutdown(worker):
    token = begin_deployment(worker.instance_id)
    worker.refresh_from_db()
    assert worker.idle_since is None
    with pytest.raises(LifecycleBlocked):
        begin_idle_drain(worker.instance_id)
    with pytest.raises(LifecycleBlocked):
        finish_deployment(worker.instance_id, "stale-token")
    finish_deployment(worker.instance_id, token)
    assert observe_idle(worker.instance_id)
    worker.refresh_from_db()
    assert worker.idle_since > timezone.now() - timedelta(seconds=5)


@pytest.mark.parametrize("value", ["", "0", "-1", "nan", "1.5"])
def test_invalid_idle_timeout_fails_closed(monkeypatch, value):
    monkeypatch.setenv("SECUREWISE_WORKER_IDLE_TIMEOUT_SECONDS", value)
    with pytest.raises(LifecycleBlocked):
        idle_timeout_seconds()
