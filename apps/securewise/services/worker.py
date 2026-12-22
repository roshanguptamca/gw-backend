from __future__ import annotations

import os
import secrets
import shutil
import socket
import tempfile
import threading
import uuid
from datetime import timedelta
from pathlib import Path

from django.db import DatabaseError, close_old_connections, transaction
from django.db.models import Q
from django.utils import timezone

from apps.securewise.models import (
    PentestSession,
    SecureWiseExecutionLease,
    SecureWiseMembership,
    SecureWiseScan,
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


def claim_next_scan() -> str | None:
    """Claim one queued scan with a compare-and-set update safe for concurrent workers."""
    now = timezone.now()
    stale_before = now - STALE_CLAIM_AFTER
    candidate = (
        SecureWiseScan.objects.filter(target_url="")
        .filter(Q(status="queued") | Q(status="worker_claimed", worker_claimed_at__lt=stale_before))
        .order_by("created_at")
        .values_list("id", "status")
        .first()
    )
    if candidate is None:
        return None

    scan_id, old_status = candidate
    claim_filter = Q(status="queued")
    if old_status == "worker_claimed":
        claim_filter = Q(status="worker_claimed", worker_claimed_at__lt=stale_before)
    claimed = SecureWiseScan.objects.filter(Q(id=scan_id) & claim_filter).update(
        status="worker_claimed",
        worker_claimed_at=now,
    )
    return str(scan_id) if claimed == 1 else None


def process_next_scan() -> str | None:
    scan_id = claim_next_scan()
    if scan_id is None:
        return None

    from apps.securewise.services.scanner import ScannerRunner

    ScannerRunner().run_scan(scan_id)
    return scan_id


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


EXPERIMENTAL_CRASH_MESSAGE = (
    "The worker stopped responding while running this experimental low-resource assessment (most likely "
    "out of memory or a crash). It was not retried automatically and no results were produced."
)
STALE_EXECUTION_MESSAGE = "Worker lease expired during execution; manual retry is required."


def _fail_stale_running_jobs(now, stale_before) -> None:
    """Fail interrupted executions instead of replaying potentially non-idempotent assessments."""
    public = Q(scanner_metadata__has_key="public_https_metadata") & Q(scanner_metadata__public_https_metadata=True)
    SecureWiseScan.objects.filter(
        status__in=tuple(status for status in _SCAN_ACTIVE_STATUSES if status != "worker_claimed"),
        worker_claimed_at__lt=stale_before,
    ).exclude(public).update(
        status="failed",
        completed_at=now,
        worker_claimed_at=None,
        error_message=STALE_EXECUTION_MESSAGE,
        updated_at=now,
    )
    SecureWiseScan.objects.filter(
        public,
        status__in=_SCAN_ACTIVE_STATUSES,
        worker_claimed_at__lt=stale_before,
    ).update(
        status="failed",
        completed_at=now,
        worker_claimed_at=None,
        error_message="Public check worker stopped responding; not retried automatically.",
        updated_at=now,
    )
    if not (is_lightweight_worker() or is_website_passive_worker()):
        PentestSession.objects.filter(
            status="running",
            worker_claimed_at__lt=stale_before,
            experimental_low_resource=True,
        ).update(
            status="failed",
            completed_at=now,
            worker_claimed_at=None,
            error_message=EXPERIMENTAL_CRASH_MESSAGE,
            updated_at=now,
        )
        PentestSession.objects.filter(
            status="running",
            worker_claimed_at__lt=stale_before,
            experimental_low_resource=False,
        ).update(
            status="failed",
            completed_at=now,
            worker_claimed_at=None,
            error_message=STALE_EXECUTION_MESSAGE,
            updated_at=now,
        )


def claim_next_job(worker_id: str = "") -> tuple[str, str] | None:
    """Atomically claim the oldest queued job behind the global execution slot."""
    now = timezone.now()
    with transaction.atomic():
        lease, _ = SecureWiseExecutionLease.objects.select_for_update().get_or_create(key="global")
        if lease.job_id:
            if lease.heartbeat_at and lease.heartbeat_at < now - STALE_CLAIM_AFTER:
                _fail_stale_running_jobs(now, now - STALE_CLAIM_AFTER)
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
    """Claim a job while the global queue lease row is locked."""
    stale_before = now - STALE_CLAIM_AFTER
    _fail_stale_running_jobs(now, stale_before)
    registration = None
    if worker_id:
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
            if not registration.active_job_started_at or registration.active_job_started_at < stale_before:
                SecureWiseWorkerRegistration.objects.filter(
                    worker_id=worker_id,
                    active_job_id=registration.active_job_id,
                    active_job_started_at=registration.active_job_started_at,
                ).update(active_job_id="", active_job_type="", active_job_started_at=None)
                registration.refresh_from_db()
            if registration.active_job_id:
                active_model = {
                    "scan": SecureWiseScan,
                    "pentest": PentestSession,
                }.get(registration.active_job_type)
                if active_model is None:
                    SecureWiseWorkerRegistration.objects.filter(
                        worker_id=worker_id,
                        active_job_id=registration.active_job_id,
                        active_job_type=registration.active_job_type,
                    ).update(active_job_id="", active_job_type="", active_job_started_at=None)
                    return None
            if registration.active_job_id:
                active_job = active_model.objects.filter(
                    id=registration.active_job_id,
                ).first()
                if (
                    active_job is None
                    or active_job.status
                    not in (
                        {"worker_claimed"} if registration.active_job_type == "scan" else {"worker_claimed", "running"}
                    )
                    or (
                        active_job.status == "worker_claimed"
                        and (active_job.worker_claimed_at is None or active_job.worker_claimed_at < stale_before)
                    )
                ):
                    SecureWiseWorkerRegistration.objects.filter(
                        worker_id=worker_id,
                        active_job_id=registration.active_job_id,
                        active_job_type=registration.active_job_type,
                    ).update(active_job_id="", active_job_type="", active_job_started_at=None)
                    registration.refresh_from_db()
            if registration.active_job_id:
                return None
    elif is_autopentest_api_worker() or is_website_passive_worker():
        return None

    candidates = []
    for job_type, model in (("scan", SecureWiseScan), ("pentest", PentestSession)):
        if is_lightweight_worker() and job_type == "pentest":
            continue
        if is_autopentest_api_worker() and job_type == "scan":
            continue
        if is_website_passive_worker() and job_type == "pentest":
            continue
        eligible = model.objects.filter(
            Q(status="queued") | (Q(status="worker_claimed") & Q(worker_claimed_at__lt=stale_before))
        )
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
                if session.experimental_low_resource and candidate[1] != "queued":
                    # A stale claim means the previous worker died mid-run; never loop a crashing job.
                    PentestSession.objects.filter(id=session.id, status=candidate[1]).update(
                        status="failed",
                        error_message=EXPERIMENTAL_CRASH_MESSAGE,
                        completed_at=now,
                        worker_claimed_at=None,
                    )
                    continue
            candidates.append((candidate[2], job_type, candidate[0], candidate[1]))
            break
    if not candidates:
        return None

    _, job_type, job_id, old_status = min(candidates)
    model = SecureWiseScan if job_type == "scan" else PentestSession
    if registration:
        reserved = SecureWiseWorkerRegistration.objects.filter(worker_id=worker_id, active_job_id="").update(
            active_job_id=str(job_id),
            active_job_type=job_type,
            active_job_started_at=now,
        )
        if reserved != 1:
            return None
    claim_filter = Q(status="queued")
    if old_status != "queued":
        claim_filter = Q(status="worker_claimed", worker_claimed_at__lt=stale_before)
    claimed = model.objects.filter(Q(id=job_id) & claim_filter).update(status="worker_claimed", worker_claimed_at=now)
    if claimed != 1 and registration:
        release_worker_job(worker_id, str(job_id))
    return (job_type, str(job_id)) if claimed == 1 else None


def release_worker_job(worker_id: str, job_id: str, fencing_token: str | None = None) -> None:
    with transaction.atomic():
        lease_filter = SecureWiseExecutionLease.objects.filter(
            key="global",
            worker_id=worker_id,
            job_id=job_id,
        )
        if fencing_token:
            lease_filter = lease_filter.filter(fencing_token=fencing_token)
        released = lease_filter.update(
            job_id="",
            job_type="",
            worker_id="",
            fencing_token="",
            acquired_at=None,
            heartbeat_at=None,
        )
        if worker_id and released == 1:
            SecureWiseWorkerRegistration.objects.filter(worker_id=worker_id, active_job_id=job_id).update(
                active_job_id="",
                active_job_type="",
                active_job_started_at=None,
            )


def recover_stale_execution_lease(*, confirmed_worker_stopped: bool, now=None) -> bool:
    """Release an abandoned slot only after every prior worker process has stopped."""
    if not confirmed_worker_stopped:
        raise ValueError("Recovery requires confirmation that all previous worker processes are stopped.")
    now = now or timezone.now()
    with transaction.atomic():
        lease = SecureWiseExecutionLease.objects.select_for_update().filter(key="global").first()
        if lease is None or not lease.job_id:
            return False
        if (
            SecureWiseWorkerRegistration.objects.filter(
                status="online",
                last_seen_at__gte=now - timedelta(seconds=45),
                active_job_id__gt="",
            )
            .exclude(worker_id=lease.worker_id)
            .exists()
        ):
            raise ValueError(
                "Another worker still reports an active job; the global execution lease was not recovered."
            )

        model = SecureWiseScan if lease.job_type == "scan" else PentestSession
        job = model.objects.filter(id=lease.job_id).first()
        if job is not None and job.status in (
            _SCAN_ACTIVE_STATUSES if lease.job_type == "scan" else ("worker_claimed", "running")
        ):
            job.status = "failed"
            job.completed_at = now
            job.worker_claimed_at = None
            job.error_message = STALE_EXECUTION_MESSAGE
            job.save(update_fields=("status", "completed_at", "worker_claimed_at", "error_message"))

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
    heartbeat = threading.Thread(
        target=_refresh_job_lease,
        args=(stop_heartbeat, job_type, job_id, worker_id, fencing_token),
        daemon=True,
    )
    heartbeat.start()
    try:
        if job_type == "scan":
            from apps.securewise.services.scanner import ScannerRunner

            ScannerRunner().run_scan(job_id, worker_id=worker_id)
        else:
            from apps.securewise.services.autopentest import PentestRunner

            PentestRunner().run_session(job_id)
        return claimed
    finally:
        stop_heartbeat.set()
        heartbeat.join(timeout=WORKER_HEARTBEAT_SECONDS + 1)
        release_worker_job(worker_id, job_id, fencing_token)


def _refresh_job_lease(
    stop: threading.Event,
    job_type: str,
    job_id: str,
    worker_id: str,
    fencing_token: str,
) -> None:
    model = SecureWiseScan if job_type == "scan" else PentestSession
    active_statuses = _SCAN_ACTIVE_STATUSES if job_type == "scan" else ("worker_claimed", "running")
    while not stop.wait(WORKER_HEARTBEAT_SECONDS):
        close_old_connections()
        now = timezone.now()
        try:
            model.objects.filter(id=job_id, status__in=active_statuses).update(worker_claimed_at=now)
            SecureWiseExecutionLease.objects.filter(
                key="global",
                worker_id=worker_id,
                job_id=job_id,
                fencing_token=fencing_token,
            ).update(heartbeat_at=now)
            if worker_id:
                SecureWiseWorkerRegistration.objects.filter(worker_id=worker_id, active_job_id=job_id).update(
                    last_seen_at=now,
                    active_job_started_at=now,
                )
        except DatabaseError:
            close_old_connections()
