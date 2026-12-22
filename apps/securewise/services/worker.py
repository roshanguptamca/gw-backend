from __future__ import annotations

import logging
import os
import secrets
import shutil
import socket
import tempfile
import threading
import time
import uuid
from datetime import timedelta
from pathlib import Path

from django.db import DatabaseError, close_old_connections, connection, transaction
from django.db.models import Q
from django.utils import timezone

from apps.securewise.models import (
    PentestSession,
    SecureWiseAssessmentRuntime,
    SecureWiseExecutionLease,
    SecureWiseMembership,
    SecureWiseScan,
    SecureWiseWorkerLifecycle,
    SecureWiseWorkerRegistration,
    securewise_encryption_key_fingerprint,
)
from apps.securewise.services.public_website import enabled as public_https_enabled
from apps.securewise.services.worker_profile import (
    EXPERIMENTAL_LOW_RESOURCE_CAPABILITY,
    LIGHTWEIGHT_CAPABILITIES,
    LIGHTWEIGHT_SCAN_TYPES,
    autopentest_api_repository_id,
    experimental_low_resource_allowed,
    is_autopentest_api_worker,
    is_lightweight_worker,
    is_website_passive_worker,
)

logger = logging.getLogger(__name__)

WORKER_CAPABILITIES = (
    "sast",
    "sca",
    "secrets",
    "iac",
    "api",
    "dast",
    "container",
    "docker_runtime",
    "autopentest_openapi_contract",
)
STALE_CLAIM_AFTER = timedelta(minutes=30)
WORKER_HEARTBEAT_SECONDS = 15
PLAYWRIGHT_RUNNER_IMAGE = "securewise-playwright:1.57.0"
_SCAN_ACTIVE_STATUSES = (
    "worker_claimed",
    "running",
    "cloning",
    "running_sast",
    "running_sca",
    "running_secrets",
    "running_iac",
    "running_container",
    "running_api",
    "running_dast",
    "normalizing",
)
_SQLITE_GLOBAL_CLAIM_LOCK = threading.Lock()


class ExecutionLeaseLost(RuntimeError):
    """Raised when an assessment runner no longer owns its fenced execution lease."""


def assert_execution_lease(worker_id: str, job_type: str, job_id: str, fencing_token: str) -> None:
    if not worker_id or not job_type or not job_id or not fencing_token:
        raise ExecutionLeaseLost("The assessment execution lease is incomplete.")
    if not SecureWiseExecutionLease.objects.filter(
        key="global",
        worker_id=worker_id,
        job_type=job_type,
        job_id=job_id,
        fencing_token=fencing_token,
    ).exists():
        raise ExecutionLeaseLost("The assessment execution lease is no longer owned by this worker.")


def register_worker(worker_id: str, *, status: str = "online") -> SecureWiseWorkerRegistration:
    from .runners import discover_runner_capabilities
    from .url_security import url_egress_enforced

    runner_type = os.environ.get("SECUREWISE_RUNNER_TYPE", "linux_worker")
    if runner_type not in {"local", "linux_worker", "github_actions"}:
        runner_type = "linux_worker"
    discovered = discover_runner_capabilities(runner_type=runner_type)
    capabilities = list(discovered.capabilities)
    if is_lightweight_worker():
        capabilities = list(LIGHTWEIGHT_CAPABILITIES)
    if (
        not is_lightweight_worker()
        and not is_autopentest_api_worker()
        and not is_website_passive_worker()
        and url_egress_enforced()
    ):
        capabilities.append("url_egress_restricted")
    metrics = worker_resource_metrics()
    metrics.update(discovered.as_dict())
    metrics.update(
        {
            "worker_pid": os.getpid(),
            "worker_hostname": socket.gethostname(),
            "worker_container_id": socket.gethostname() if Path("/.dockerenv").exists() else "",
            "worker_process_start_ticks": _process_start_ticks(os.getpid()),
            "worker_process_group_id": _process_group_id(os.getpid()),
        }
    )
    metrics["encryption_key_fingerprint"] = securewise_encryption_key_fingerprint()
    metrics["provider"] = os.environ.get("SECUREWISE_RUNNER_PROVIDER", "self_hosted")[:40]
    metrics["worker_profile"] = (
        "lightweight"
        if is_lightweight_worker()
        else (
            "autopentest_api"
            if is_autopentest_api_worker()
            else "website_passive" if is_website_passive_worker() else "standard"
        )
    )
    registration, _ = SecureWiseWorkerRegistration.objects.update_or_create(
        worker_id=worker_id,
        defaults={
            "capabilities": capabilities,
            "metrics": metrics,
            "status": status,
            "last_seen_at": timezone.now(),
        },
    )
    return registration


def worker_resource_metrics() -> dict:
    """Collect best-effort host metrics without requiring an additional dependency."""
    metrics = {}
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith(("VmRSS:", "VmHWM:")):
                name, value, *_ = line.split()
                metrics[name.rstrip(":").lower() + "_kb"] = int(value)
    except OSError:
        pass
    try:
        disk = shutil.disk_usage(tempfile.gettempdir())
        metrics["temp_disk_free_bytes"] = disk.free
        metrics["temp_disk_total_bytes"] = disk.total
    except OSError:
        pass
    try:
        metrics["load_average_1m"] = round(os.getloadavg()[0], 2)
    except (AttributeError, OSError):
        pass
    return metrics


def _process_start_ticks(pid: int) -> int | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
        fields = stat[stat.rfind(")") + 2 :].split()
        return int(fields[19])
    except (OSError, ValueError, IndexError):
        return None


def _process_group_id(pid: int) -> int | None:
    try:
        return os.getpgid(pid)
    except OSError:
        return None


def isolate_worker_process_group() -> int:
    try:
        os.setpgrp()
        group_id = os.getpgid(os.getpid())
    except OSError as exc:
        raise RuntimeError("The worker could not establish an isolated process group.") from exc
    if group_id != os.getpid():
        raise RuntimeError("The worker process group is not isolated.")
    return group_id


def heartbeat_worker(worker_id: str, *, include_offline: bool = False) -> None:
    statuses = ("online", "offline") if include_offline else ("online",)
    registration = SecureWiseWorkerRegistration.objects.filter(
        worker_id=worker_id,
        status__in=statuses,
    ).first()
    if registration is None:
        return
    metrics = registration.metrics if isinstance(registration.metrics, dict) else {}
    registration.last_seen_at = timezone.now()
    registration.metrics = {**metrics, **worker_resource_metrics()}
    registration.save(update_fields=["last_seen_at", "metrics"])


def default_worker_id() -> str:
    return f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"


def _worker_can_run_url_scan(worker_id: str) -> bool:
    if not worker_id:
        return False
    from .url_security import url_egress_enforced

    if not url_egress_enforced():
        return False
    registration = SecureWiseWorkerRegistration.objects.filter(
        worker_id=worker_id,
        status="online",
        last_seen_at__gte=timezone.now() - timedelta(seconds=45),
    ).first()
    return bool(registration and "url_egress_restricted" in (registration.capabilities or []))


def _worker_supports_pentest(registration: SecureWiseWorkerRegistration, session: PentestSession) -> bool:
    capabilities = set(registration.capabilities or ())
    metrics = registration.metrics if isinstance(registration.metrics, dict) else {}
    if session.experimental_low_resource and not _experimental_session_allowed(session, metrics):
        return False
    if metrics.get("worker_profile") == "autopentest_api":
        if (
            session.mode != "authenticated_api"
            or not session.authorization_confirmed
            or str(session.repository_id) != autopentest_api_repository_id()
        ):
            return False
    if session.mode != "passive":
        reported_fingerprint = metrics.get("encryption_key_fingerprint")
        if (
            not isinstance(reported_fingerprint, str)
            or len(reported_fingerprint) != 64
            or not reported_fingerprint.isascii()
            or not secrets.compare_digest(
                reported_fingerprint,
                securewise_encryption_key_fingerprint(),
            )
        ):
            return False
    if session.mode == "approved_tests":
        config = session.get_auth_config()
        if config.get("type") != "planner":
            return False
        execution_mode = config.get("execution_mode")
        if execution_mode == "authenticated_api":
            if (
                metrics.get("worker_profile") != "autopentest_api"
                and str(session.repository_id) != autopentest_api_repository_id()
            ):
                return False
            required = {"autopentest_authenticated_api", "docker_daemon"}
        elif execution_mode == "authenticated_browser":
            required = {"playwright", "docker_daemon"}
        else:
            return False
    elif session.mode == "authenticated_api":
        required = {"autopentest_authenticated_api", "docker_daemon"}
        if metrics.get("worker_profile") != "autopentest_api":
            if str(session.repository_id) != autopentest_api_repository_id():
                return False
        if session.experimental_low_resource and EXPERIMENTAL_LOW_RESOURCE_CAPABILITY in capabilities:
            required = {EXPERIMENTAL_LOW_RESOURCE_CAPABILITY, "docker_daemon"}
    elif session.mode == "authenticated_browser":
        required = {"playwright", "docker_daemon"}
    elif session.mode in {"passive", "security_planning"}:
        required = {"autopentest_openapi_contract"}
    else:
        return False
    return required.issubset(capabilities)


def _experimental_session_allowed(session: PentestSession, metrics: dict) -> bool:
    """Re-check every hard gate at claim time; only the CPU/RAM recommendation is relaxed."""
    from apps.securewise.permissions import ADMIN_ROLES

    created_by_admin = bool(
        session.created_by_id
        and SecureWiseMembership.objects.filter(
            organization_id=session.organization_id,
            user_id=session.created_by_id,
            role__in=ADMIN_ROLES,
        ).exists()
    )
    return (
        experimental_low_resource_allowed()
        and metrics.get("worker_profile") == "autopentest_api"
        and session.mode == "authenticated_api"
        and session.authorization_confirmed
        and str(session.repository_id) == autopentest_api_repository_id()
        and created_by_admin
    )


STALE_EXECUTION_MESSAGE = "Worker lease expired during execution; manual retry is required."


def claim_next_job(worker_id: str = "") -> tuple[str, str] | None:
    """Atomically claim the oldest queued job behind the global execution slot."""
    if connection.vendor == "sqlite":
        # SQLite ignores select_for_update; serialize same-process claimers to avoid shared-cache lock upgrades.
        with _SQLITE_GLOBAL_CLAIM_LOCK:
            return _claim_next_job_transaction(worker_id)
    return _claim_next_job_transaction(worker_id)


def _claim_next_job_transaction(worker_id: str) -> tuple[str, str] | None:
    now = timezone.now()
    with transaction.atomic():
        lease, _ = SecureWiseExecutionLease.objects.select_for_update().get_or_create(key="global")
        if lease.job_id or lease.maintenance_mode:
            return None
        if not worker_id:
            return None
        if (
            SecureWiseScan.objects.filter(status__in=_SCAN_ACTIVE_STATUSES).exists()
            or PentestSession.objects.filter(status__in=("worker_claimed", "running")).exists()
        ):
            return None

        claimed = _claim_next_job_locked(worker_id, now)
        if claimed is None:
            return None
        job_type, job_id = claimed
        lease.job_type = job_type
        lease.job_id = job_id
        lease.worker_id = worker_id
        lease.fencing_token = secrets.token_hex(32)
        lease.acquired_at = now
        lease.heartbeat_at = now
        lease.save(
            update_fields=(
                "job_type",
                "job_id",
                "worker_id",
                "fencing_token",
                "acquired_at",
                "heartbeat_at",
            )
        )
        return claimed


def _claim_next_job_locked(worker_id: str, now) -> tuple[str, str] | None:
    """Claim a queued job while the global execution slot is locked."""
    registration = SecureWiseWorkerRegistration.objects.filter(worker_id=worker_id, status="online").first()
    if registration is None or registration.last_seen_at < now - timedelta(seconds=45):
        return None
    if is_autopentest_api_worker():
        metrics = registration.metrics if isinstance(registration.metrics, dict) else {}
        if metrics.get("worker_profile") != "autopentest_api":
            return None
    if is_website_passive_worker():
        metrics = registration.metrics if isinstance(registration.metrics, dict) else {}
        if metrics.get("worker_profile") != "website_passive":
            return None
    if registration.active_job_id:
        return None

    candidates = []
    for job_type, model in (("scan", SecureWiseScan), ("pentest", PentestSession)):
        if is_lightweight_worker() and job_type == "pentest":
            continue
        if is_autopentest_api_worker() and job_type == "scan":
            continue
        if is_website_passive_worker() and job_type == "pentest":
            continue
        eligible = model.objects.filter(status="queued")
        if job_type == "scan" and not _worker_can_run_url_scan(worker_id):
            eligible = eligible.filter(target_url="")
        if job_type == "scan":
            public = Q(scanner_metadata__has_key="public_https_metadata") & Q(
                scanner_metadata__public_https_metadata=True
            )
            if not (is_website_passive_worker() and public_https_enabled()):
                eligible = eligible.exclude(public)
            else:
                eligible = eligible.exclude(public & ~Q(status="queued"))
        if is_website_passive_worker() and job_type == "scan":
            eligible = eligible.filter(
                Q(testing_authorization__isnull=False) | public,
                scan_type="dast",
                repository__isnull=True,
                docker_image="",
                api_spec_url="",
            ).exclude(target_url="")
        if is_lightweight_worker() and job_type == "scan":
            eligible = eligible.filter(
                scan_type__in=tuple(sorted(LIGHTWEIGHT_SCAN_TYPES)),
                target_url="",
                docker_image="",
                api_spec_url="",
            )
        if is_autopentest_api_worker() and job_type == "pentest":
            repository_id = autopentest_api_repository_id()
            if repository_id is None:
                continue
            eligible = eligible.filter(
                mode="authenticated_api",
                authorization_confirmed=True,
                repository_id=repository_id,
            )
        for candidate in eligible.order_by("created_at").values_list("id", "status", "created_at")[:50]:
            if worker_id and job_type == "scan":
                from apps.securewise.services.runners import worker_supports_scan

                scan = SecureWiseScan.objects.get(id=candidate[0])
                supported, _ = worker_supports_scan(registration, scan, now=now)
                if not supported:
                    continue
            elif job_type == "pentest":
                session = PentestSession.objects.get(id=candidate[0])
                if session.experimental_low_resource and not worker_id:
                    continue
                if worker_id and not _worker_supports_pentest(registration, session):
                    continue
            candidates.append((candidate[2], job_type, candidate[0], candidate[1]))
            break
    if not candidates:
        return None

    _, job_type, job_id, old_status = min(candidates)
    model = SecureWiseScan if job_type == "scan" else PentestSession
    reserved = SecureWiseWorkerRegistration.objects.filter(worker_id=worker_id, active_job_id="").update(
        active_job_id=str(job_id),
        active_job_type=job_type,
        active_job_started_at=now,
    )
    if reserved != 1:
        return None
    claimed = model.objects.filter(id=job_id, status="queued").update(status="worker_claimed", worker_claimed_at=now)
    if claimed != 1:
        SecureWiseWorkerRegistration.objects.filter(
            worker_id=worker_id,
            active_job_id=str(job_id),
            active_job_type=job_type,
        ).update(active_job_id="", active_job_type="", active_job_started_at=None)
    return (job_type, str(job_id)) if claimed == 1 else None


def release_worker_job(worker_id: str, job_id: str, fencing_token: str) -> bool:
    with transaction.atomic():
        lease = (
            SecureWiseExecutionLease.objects.select_for_update()
            .filter(
                key="global",
                worker_id=worker_id,
                job_id=job_id,
                fencing_token=fencing_token,
            )
            .first()
        )
        if lease is None or not _assessment_is_terminal(lease.job_type, job_id):
            return False
        registration = SecureWiseWorkerRegistration.objects.select_for_update().filter(worker_id=worker_id).first()
        if (
            registration is None
            or registration.active_job_id != job_id
            or registration.active_job_type != lease.job_type
            or not _assessment_runtime_terminated(registration, job_id)
        ):
            return False
        released = SecureWiseExecutionLease.objects.filter(
            key="global",
            worker_id=worker_id,
            job_type=lease.job_type,
            job_id=job_id,
            fencing_token=fencing_token,
        ).update(
            job_id="",
            job_type="",
            worker_id="",
            fencing_token="",
            acquired_at=None,
            heartbeat_at=None,
        )
        if released != 1:
            return False
        SecureWiseWorkerRegistration.objects.filter(worker_id=worker_id, active_job_id=job_id).update(
            active_job_id="",
            active_job_type="",
            active_job_started_at=None,
        )
        return True


def recover_stale_execution_lease(
    *,
    confirmed_worker_stopped: bool,
    confirmed_runtime_terminated: bool,
    now=None,
) -> bool:
    """Recover a stale lease only when ownership and runtime termination are verified."""
    if not confirmed_worker_stopped:
        raise ValueError("Recovery requires confirmation that all previous worker processes are stopped.")
    if not confirmed_runtime_terminated:
        raise ValueError("Recovery requires confirmation that all assessment runtimes have terminated.")
    now = now or timezone.now()
    with transaction.atomic():
        lease = SecureWiseExecutionLease.objects.select_for_update().filter(key="global").first()
        if lease is None or not lease.job_id:
            return False
        if lease.job_type not in {"scan", "pentest"} or not lease.worker_id or not lease.fencing_token:
            raise ValueError("The global lease is incomplete; administrator intervention is required.")
        stale_before = now - timedelta(seconds=45)
        if lease.heartbeat_at is None or lease.heartbeat_at >= stale_before:
            raise ValueError("The execution lease heartbeat is still fresh; recovery was refused.")

        registration = (
            SecureWiseWorkerRegistration.objects.select_for_update()
            .filter(
                worker_id=lease.worker_id,
            )
            .first()
        )
        if registration is None:
            raise ValueError("The lease owner registration is missing; administrator intervention is required.")
        if registration.last_seen_at >= stale_before:
            raise ValueError("The lease owner heartbeat is still fresh; recovery was refused.")
        if registration.active_job_id != lease.job_id or registration.active_job_type != lease.job_type:
            raise ValueError(
                "The lease owner does not match the recorded active job; administrator intervention is required."
            )
        if not _worker_process_terminated(registration):
            raise ValueError("The lease owner process is still active; administrator intervention is required.")
        if SecureWiseWorkerRegistration.objects.filter(
            status__in=("online", "draining"),
            last_seen_at__gte=stale_before,
            active_job_id__gt="",
        ).exists():
            raise ValueError("A live worker still reports an active job; the global execution lease was not recovered.")

        model = SecureWiseScan if lease.job_type == "scan" else PentestSession
        job = model.objects.filter(id=lease.job_id).first()
        if job is None:
            raise ValueError("The leased assessment is missing; administrator intervention is required.")
        active_statuses = _SCAN_ACTIVE_STATUSES if lease.job_type == "scan" else ("worker_claimed", "running")
        if job.status in active_statuses:
            if job.worker_claimed_at is None or job.worker_claimed_at >= stale_before:
                raise ValueError("The assessment execution heartbeat is still fresh; recovery was refused.")
            if not _assessment_runtime_terminated(registration, lease.job_id):
                raise ValueError(
                    "Assessment runtime termination could not be verified; administrator intervention is required."
                )
            job.status = "failed"
            job.completed_at = now
            job.worker_claimed_at = None
            job.error_message = STALE_EXECUTION_MESSAGE
            job.save(update_fields=("status", "completed_at", "worker_claimed_at", "error_message"))
        elif job.status not in {"completed", "completed_with_warnings", "completed_partial", "cancelled", "failed"}:
            raise ValueError("The assessment state is not recoverable; administrator intervention is required.")
        elif not _assessment_runtime_terminated(registration, lease.job_id):
            raise ValueError(
                "Assessment runtime termination could not be verified; administrator intervention is required."
            )

        SecureWiseWorkerRegistration.objects.filter(
            worker_id=lease.worker_id,
            active_job_id=lease.job_id,
        ).update(active_job_id="", active_job_type="", active_job_started_at=None)
        lease.job_id = ""
        lease.job_type = ""
        lease.worker_id = ""
        lease.fencing_token = ""
        lease.acquired_at = None
        lease.heartbeat_at = None
        lease.save(
            update_fields=(
                "job_id",
                "job_type",
                "worker_id",
                "fencing_token",
                "acquired_at",
                "heartbeat_at",
            )
        )
        return True


def begin_global_queue_drain(*, timeout_seconds: int, poll_interval: float = 1.0) -> None:
    if timeout_seconds <= 0 or poll_interval <= 0:
        raise ValueError("Drain timeout and poll interval must be greater than zero.")
    with transaction.atomic():
        lease, _ = SecureWiseExecutionLease.objects.select_for_update().get_or_create(key="global")
        lifecycle = SecureWiseWorkerLifecycle.objects.select_for_update().filter(key="global").first()
        if lifecycle and lifecycle.state not in {"unknown", "running"}:
            raise ValueError("Worker lifecycle transition prevents a deployment drain.")
        lease.maintenance_mode = True
        lease.save(update_fields=("maintenance_mode",))
        SecureWiseWorkerRegistration.objects.filter(status="online").update(status="draining")

    deadline = timezone.now() + timedelta(seconds=timeout_seconds)
    while timezone.now() < deadline:
        if global_queue_is_idle():
            return
        time.sleep(poll_interval)
    raise TimeoutError("The assessment queue did not become idle before the drain timeout.")


def global_queue_is_idle() -> bool:
    lease = SecureWiseExecutionLease.objects.filter(key="global").first()
    if lease is not None and lease.job_id:
        return False
    if SecureWiseScan.objects.filter(status__in=_SCAN_ACTIVE_STATUSES).exists():
        return False
    if PentestSession.objects.filter(status__in=("worker_claimed", "running")).exists():
        return False
    if SecureWiseAssessmentRuntime.objects.exclude(status="completed").exists():
        return False
    return not SecureWiseWorkerRegistration.objects.filter(active_job_id__gt="").exists()


def resume_global_queue() -> None:
    with transaction.atomic():
        lease, _ = SecureWiseExecutionLease.objects.select_for_update().get_or_create(key="global")
        lifecycle = SecureWiseWorkerLifecycle.objects.select_for_update().filter(key="global").first()
        if lifecycle and (lifecycle.state not in {"unknown", "running"} or lifecycle.deployment_token):
            raise ValueError("Worker lifecycle transition prevents resuming queue claims.")
        if lease.job_id:
            raise ValueError("The global execution lease is occupied; the queue cannot be resumed.")
        if not global_queue_is_idle():
            raise ValueError("Active assessment state remains; the queue cannot be resumed.")
        lease.maintenance_mode = False
        lease.save(update_fields=("maintenance_mode",))


def process_next_job(worker_id: str = "") -> tuple[str, str] | None:
    claimed = claim_next_job(worker_id)
    if claimed is None:
        return None
    job_type, job_id = claimed
    fencing_token = (
        SecureWiseExecutionLease.objects.filter(
            key="global",
            worker_id=worker_id,
            job_id=job_id,
        )
        .values_list("fencing_token", flat=True)
        .first()
    )
    if not fencing_token:
        return None
    stop_heartbeat = threading.Event()
    lease_lost = threading.Event()
    heartbeat = threading.Thread(
        target=_refresh_job_lease,
        args=(stop_heartbeat, job_type, job_id, worker_id, fencing_token, lease_lost),
        daemon=True,
    )
    heartbeat.start()
    try:
        assert_execution_lease(worker_id, job_type, job_id, fencing_token)
        from apps.securewise.runtime.assessment_runtime import assessment_runtime_context

        with assessment_runtime_context(
            job_type=job_type,
            job_id=job_id,
            worker_id=worker_id,
            execution_lease_id="global",
            fencing_token=fencing_token,
        ):
            if job_type == "scan":
                from apps.securewise.services.scanner import ScannerRunner

                ScannerRunner().run_scan(
                    job_id,
                    worker_id=worker_id,
                    fencing_token=fencing_token,
                    lease_lost=lease_lost,
                )
            else:
                from apps.securewise.services.autopentest import PentestRunner

                PentestRunner().run_session(
                    job_id,
                    worker_id=worker_id,
                    fencing_token=fencing_token,
                    lease_lost=lease_lost,
                )
        return claimed
    finally:
        stop_heartbeat.set()
        heartbeat.join(timeout=WORKER_HEARTBEAT_SECONDS + 1)
        if lease_lost.is_set() or not release_worker_job(worker_id, job_id, fencing_token):
            SecureWiseWorkerRegistration.objects.filter(worker_id=worker_id).update(status="draining")
            logger.error(
                "Retaining the global execution lease for assessment %s because completion or runtime termination "
                "was not verified.",
                job_id,
            )


def _refresh_job_lease(
    stop: threading.Event,
    job_type: str,
    job_id: str,
    worker_id: str,
    fencing_token: str,
    lease_lost: threading.Event | None = None,
) -> None:
    model = SecureWiseScan if job_type == "scan" else PentestSession
    active_statuses = _SCAN_ACTIVE_STATUSES if job_type == "scan" else ("worker_claimed", "running")
    while not stop.wait(WORKER_HEARTBEAT_SECONDS):
        close_old_connections()
        now = timezone.now()
        try:
            with transaction.atomic():
                renewed = SecureWiseExecutionLease.objects.filter(
                    key="global",
                    worker_id=worker_id,
                    job_type=job_type,
                    job_id=job_id,
                    fencing_token=fencing_token,
                ).update(heartbeat_at=now)
                if renewed != 1:
                    if lease_lost is not None:
                        lease_lost.set()
                    return
                model.objects.filter(id=job_id, status__in=active_statuses).update(worker_claimed_at=now)
                SecureWiseWorkerRegistration.objects.filter(
                    worker_id=worker_id,
                    active_job_id=job_id,
                    active_job_type=job_type,
                ).update(
                    last_seen_at=now,
                    active_job_started_at=now,
                )
        except DatabaseError:
            close_old_connections()
            if lease_lost is not None:
                lease_lost.set()
            return


def _assessment_runtime_terminated(registration, job_id: str) -> bool:
    from apps.securewise.runtime.assessment_runtime import process_group_is_terminated

    runtimes = SecureWiseAssessmentRuntime.objects.filter(job_id=job_id)
    for runtime in runtimes:
        if (
            not runtime.job_type
            or not runtime.worker_id
            or runtime.execution_lease_id != "global"
            or not runtime.fencing_token
        ):
            return False
        if runtime.runtime_type == "docker_build" and runtime.status in {"starting", "running", "unknown"}:
            return False
        if runtime.status != "completed" and runtime.process_group_id is None:
            return False
        if runtime.process_group_id is not None and not process_group_is_terminated(runtime.process_group_id):
            return False

    metrics = registration.metrics if isinstance(registration.metrics, dict) else {}
    if metrics.get("docker_available") is not True:
        if set(registration.capabilities or ()) & {
            "docker_daemon",
            "docker_runtime",
            "playwright",
            "autopentest_authenticated_api",
        }:
            return False
        return True
    from apps.securewise.runtime.docker_runner import running_securewise_assessment_containers

    running_containers = running_securewise_assessment_containers(job_id)
    return running_containers == []


def _assessment_is_terminal(job_type: str, job_id: str) -> bool:
    model = SecureWiseScan if job_type == "scan" else PentestSession
    terminal_statuses = (
        {"completed", "completed_with_warnings", "completed_partial", "cancelled", "failed"}
        if job_type == "scan"
        else {"completed", "completed_with_warnings", "cancelled", "failed"}
    )
    return model.objects.filter(id=job_id, status__in=terminal_statuses).exists()


def _worker_process_terminated(registration) -> bool:
    metrics = registration.metrics if isinstance(registration.metrics, dict) else {}
    pid = metrics.get("worker_pid")
    host = metrics.get("worker_hostname")
    if type(pid) is not int or pid <= 0 or not isinstance(host, str) or not host:
        return False
    expected_start = metrics.get("worker_process_start_ticks")
    if host == socket.gethostname():
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            process_terminated = True
        except PermissionError:
            return False
        except OSError:
            return False
        else:
            actual_start = _process_start_ticks(pid)
            if actual_start is None or expected_start is None:
                return False
            process_terminated = actual_start != expected_start
        if not process_terminated:
            return False
        group_id = metrics.get("worker_process_group_id")
        if type(group_id) is not int:
            return False
        from apps.securewise.runtime.assessment_runtime import process_group_is_terminated

        return process_group_is_terminated(group_id)

    container_id = metrics.get("worker_container_id")
    if not isinstance(container_id, str) or not container_id:
        return False
    from apps.securewise.runtime.docker_runner import docker_container_running

    running = docker_container_running(container_id)
    return running is False
