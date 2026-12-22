"""Fail-closed state transitions for the single-worker lifecycle.

These primitives do not themselves schedule or terminate EC2 instances.
"""

from __future__ import annotations

import os
import re
import secrets
from datetime import timedelta

from django.db import connection, transaction
from django.utils import timezone

from rest_framework.exceptions import APIException

from apps.securewise.models import (
    PentestSession,
    SecureWiseAssessmentRuntime,
    SecureWiseExecutionLease,
    SecureWiseScan,
    SecureWiseWorkerLifecycle,
    SecureWiseWorkerRegistration,
)
from apps.securewise.services.worker import _SCAN_ACTIVE_STATUSES


class LifecycleBlocked(RuntimeError):
    """A lifecycle action cannot be performed safely."""


class WorkerTerminating(APIException):
    """Submission must be retried after worker termination is resolved."""

    status_code = 503
    default_code = "worker_terminating"
    default_detail = "Worker is shutting down. Your assessment will be retried automatically."
    wait = 30


def idle_timeout_seconds() -> int:
    value = os.environ.get("SECUREWISE_WORKER_IDLE_TIMEOUT_SECONDS", "3600")
    if not re.fullmatch(r"[1-9][0-9]{0,8}", value):
        raise LifecycleBlocked("The worker idle timeout must be a positive number of seconds.")
    return int(value)


def _lock_state():
    if not connection.in_atomic_block:
        raise RuntimeError("Lifecycle state requires an atomic transaction.")
    lease, _ = SecureWiseExecutionLease.objects.select_for_update().get_or_create(key="global")
    lifecycle, _ = SecureWiseWorkerLifecycle.objects.select_for_update().get_or_create(key="global")
    return lease, lifecycle


def _has_work(lease, lifecycle) -> bool:
    return bool(
        lease.job_id
        or lifecycle.deployment_token
        or SecureWiseScan.objects.filter(status__in=("queued", *_SCAN_ACTIVE_STATUSES)).exists()
        or PentestSession.objects.filter(status__in=("queued", "worker_claimed", "running")).exists()
        or SecureWiseAssessmentRuntime.objects.exclude(status="completed").exists()
        or SecureWiseWorkerRegistration.objects.filter(active_job_id__gt="").exists()
    )


def record_submission() -> None:
    """Fence a queued submission inside its caller's database transaction."""
    lease, lifecycle = _lock_state()
    if lifecycle.state in {"terminating", "termination_unknown"}:
        raise WorkerTerminating()
    if lifecycle.state == "draining":
        if not lifecycle.transition_token or not lease.maintenance_mode:
            raise LifecycleBlocked("Idle drain ownership could not be verified.")
        lifecycle.state = "running"
        lifecycle.transition_token = ""
        lease.maintenance_mode = False
        lease.save(update_fields=("maintenance_mode",))
    lifecycle.idle_since = None
    lifecycle.save(update_fields=("state", "transition_token", "idle_since", "updated_at"))


def observe_idle(instance_id: str) -> bool:
    """Persist an idle observation, without authorizing EC2 termination."""
    with transaction.atomic():
        lease, lifecycle = _lock_state()
        if lifecycle.state != "running" or lifecycle.instance_id != instance_id:
            raise LifecycleBlocked("The running instance could not be verified.")
        if lease.maintenance_mode or _has_work(lease, lifecycle):
            lifecycle.idle_since = None
        elif lifecycle.idle_since is None:
            lifecycle.idle_since = timezone.now()
        lifecycle.save(update_fields=("idle_since", "updated_at"))
        return lifecycle.idle_since is not None


def begin_idle_drain(instance_id: str) -> str:
    """Block claims after a continuous idle interval, using a fenced transition."""
    with transaction.atomic():
        lease, lifecycle = _lock_state()
        if lifecycle.state != "running" or lifecycle.instance_id != instance_id:
            raise LifecycleBlocked("The running instance could not be verified.")
        if lease.maintenance_mode or _has_work(lease, lifecycle) or lifecycle.idle_since is None:
            raise LifecycleBlocked("The worker is not idle.")
        if timezone.now() < lifecycle.idle_since + timedelta(seconds=idle_timeout_seconds()):
            raise LifecycleBlocked("The idle timeout has not elapsed.")
        token = secrets.token_hex(32)
        lifecycle.state = "draining"
        lifecycle.transition_token = token
        lifecycle.save(update_fields=("state", "transition_token", "updated_at"))
        lease.maintenance_mode = True
        lease.save(update_fields=("maintenance_mode",))
        return token


def commit_idle_termination(
    instance_id: str, token: str, *, runtimes_verified: bool, deployment_lock_held: bool
) -> None:
    """Commit a fenced shutdown only after independent host checks succeed."""
    with transaction.atomic():
        lease, lifecycle = _lock_state()
        if (
            lifecycle.state != "draining"
            or lifecycle.instance_id != instance_id
            or not token
            or not secrets.compare_digest(lifecycle.transition_token, token)
            or not lease.maintenance_mode
            or not runtimes_verified
            or not deployment_lock_held
            or _has_work(lease, lifecycle)
        ):
            raise LifecycleBlocked("Shutdown preconditions could not be verified.")
        lifecycle.state = "terminating"
        lifecycle.save(update_fields=("state", "updated_at"))


def begin_deployment(instance_id: str) -> str:
    with transaction.atomic():
        _, lifecycle = _lock_state()
        if lifecycle.state != "running" or lifecycle.instance_id != instance_id or lifecycle.deployment_token:
            raise LifecycleBlocked("Deployment cannot acquire the lifecycle fence.")
        token = secrets.token_hex(32)
        lifecycle.deployment_token = token
        lifecycle.idle_since = None
        lifecycle.save(update_fields=("deployment_token", "idle_since", "updated_at"))
        return token


def finish_deployment(instance_id: str, token: str) -> None:
    with transaction.atomic():
        _, lifecycle = _lock_state()
        if (
            lifecycle.instance_id != instance_id
            or not token
            or not lifecycle.deployment_token
            or not secrets.compare_digest(lifecycle.deployment_token, token)
        ):
            raise LifecycleBlocked("Deployment fence ownership could not be verified.")
        lifecycle.deployment_token = ""
        lifecycle.idle_since = None
        lifecycle.save(update_fields=("deployment_token", "idle_since", "updated_at"))
