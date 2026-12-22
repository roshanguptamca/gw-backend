from __future__ import annotations

import json
import os
import random
import re
import secrets
import socket
import time
import uuid
from datetime import timedelta
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections, connection
from django.utils import timezone

from apps.securewise.models import SecureWiseWorkerRegistration, securewise_encryption_key_fingerprint
from apps.securewise.services.worker import (
    begin_global_queue_drain,
    default_worker_id,
    global_queue_is_idle,
    heartbeat_worker,
    isolate_worker_process_group,
    process_next_job,
    recover_stale_execution_lease,
    register_worker,
    resume_global_queue,
)

_MAX_DATABASE_RETRIES = 5
_MAX_DATABASE_RETRY_DELAY = 30
_WORKER_HEARTBEAT_MAX_AGE_SECONDS = 45


class Command(BaseCommand):
    help = "Run queued SecureWise scans in a dedicated worker process."

    def add_arguments(self, parser):
        parser.add_argument("--poll-interval", type=float, default=2.0)
        parser.add_argument("--once", action="store_true", help="Process at most one queued scan and exit.")
        parser.add_argument("--worker-id", default="")
        parser.add_argument("--drain-file", default="", help="Exit cleanly between jobs when this file exists.")
        parser.add_argument(
            "--check-connectivity",
            action="store_true",
            help="Register and heartbeat without claiming or executing any queued job.",
        )
        parser.add_argument(
            "--prepare-runtime-images",
            action="store_true",
            help="Prepare explicitly configured API and Playwright runtime images.",
        )
        parser.add_argument(
            "--verify-running",
            action="store_true",
            help="Verify a fresh worker registration for this host and report sanitized readiness.",
        )
        parser.add_argument(
            "--expected-revision",
            default="",
            help="Require a deployed worker to report this full Git commit SHA (valid with --verify-running).",
        )
        parser.add_argument(
            "--recover-stale-lease",
            action="store_true",
            help="Recover the global queue slot after all previous worker processes are confirmed stopped.",
        )
        parser.add_argument(
            "--confirm-worker-stopped",
            action="store_true",
            help="Required acknowledgement for --recover-stale-lease.",
        )
        parser.add_argument(
            "--confirm-runtime-terminated",
            action="store_true",
            help="Required acknowledgement that the assessment runtime has terminated.",
        )
        parser.add_argument(
            "--drain",
            action="store_true",
            help="Block new queue claims and wait for the active assessment to finish.",
        )
        parser.add_argument("--drain-timeout", type=int, default=300)
        parser.add_argument("--resume-queue", action="store_true", help="Resume claims after an idle check.")
        parser.add_argument("--verify-idle", action="store_true", help="Fail unless the global queue is idle.")

    def handle(self, *args, **options):
        poll_interval = options["poll_interval"]
        if poll_interval <= 0:
            raise CommandError("--poll-interval must be greater than zero")

        check_connectivity = options["check_connectivity"]
        verify_running = options.get("verify_running", False)
        expected_revision = options.get("expected_revision", "").strip().lower()
        if verify_running and check_connectivity:
            raise CommandError("--verify-running and --check-connectivity cannot be used together")
        if expected_revision and (not verify_running or not re.fullmatch(r"[0-9a-f]{40}", expected_revision)):
            raise CommandError("--expected-revision requires --verify-running and a full commit SHA")
        if options.get("recover_stale_lease", False):
            if not options.get("confirm_worker_stopped", False):
                raise CommandError("--recover-stale-lease requires --confirm-worker-stopped")
            if not options.get("confirm_runtime_terminated", False):
                raise CommandError("--recover-stale-lease requires --confirm-runtime-terminated")
            if verify_running or check_connectivity or expected_revision:
                raise CommandError("--recover-stale-lease cannot be combined with worker verification options")
            try:
                recovered = recover_stale_execution_lease(
                    confirmed_worker_stopped=True,
                    confirmed_runtime_terminated=True,
                )
            except ValueError as exc:
                raise CommandError(str(exc)) from exc
            self.stdout.write(
                "Recovered stale global queue lease." if recovered else "No stale global queue lease required recovery."
            )
            return
        if options.get("confirm_worker_stopped", False) or options.get("confirm_runtime_terminated", False):
            raise CommandError("Recovery confirmations are valid only with --recover-stale-lease")
        queue_actions = [
            options.get("drain", False),
            options.get("resume_queue", False),
            options.get("verify_idle", False),
        ]
        if sum(queue_actions) > 1:
            raise CommandError("--drain, --resume-queue, and --verify-idle are mutually exclusive")
        if options.get("drain", False):
            try:
                begin_global_queue_drain(timeout_seconds=options.get("drain_timeout", 300))
            except (TimeoutError, ValueError) as exc:
                raise CommandError(str(exc)) from exc
            self.stdout.write("Global assessment queue drained and remains in maintenance mode.")
            return
        if options.get("resume_queue", False):
            try:
                resume_global_queue()
            except ValueError as exc:
                raise CommandError(str(exc)) from exc
            self.stdout.write("Global assessment queue resumed.")
            return
        if options.get("verify_idle", False):
            if not global_queue_is_idle():
                raise CommandError("The global assessment queue is not idle.")
            self.stdout.write("Global assessment queue is idle.")
            return
        if verify_running:
            self._verify_running_worker(expected_revision)
            return

        from apps.securewise.services.worker_profile import autopentest_api_worker_configured, browser_worker_configured

        if (
            options.get("prepare_runtime_images", False)
            or autopentest_api_worker_configured()
            or browser_worker_configured()
        ):
            from apps.securewise.runtime.worker_images import (
                RuntimeImagePreparationError,
                prepare_worker_runtime_images,
            )

            try:
                prepare_worker_runtime_images(Path(__file__).resolve().parents[4])
            except RuntimeImagePreparationError as exc:
                raise CommandError(str(exc)) from exc

        if check_connectivity:
            if options["worker_id"]:
                worker_id = f"{options['worker_id'][:160]}-probe-{uuid.uuid4().hex[:12]}"
            else:
                profile = os.environ.get("SECUREWISE_WORKER_PROFILE", "standard").strip().lower() or "standard"
                worker_id = f"{socket.gethostname()[:120]}-{profile[:40]}-connectivity-probe"
        else:
            worker_id = options["worker_id"] or default_worker_id()
        if not check_connectivity:
            try:
                isolate_worker_process_group()
            except RuntimeError as exc:
                raise CommandError(str(exc)) from exc
        registration = register_worker(worker_id, status="offline" if check_connectivity else "online")
        capabilities = ", ".join(registration.capabilities) or "none"
        if check_connectivity:
            heartbeat_worker(worker_id, include_offline=True)
            registration.refresh_from_db()
            self.stdout.write("Database registration and heartbeat succeeded; no jobs were claimed.")
            self._write_health_report(registration, database_connected=True, jobs_claimed=0)
            return
        self.stdout.write(self.style.SUCCESS(f"SecureWise worker {worker_id} ready; capabilities: {capabilities}"))

        database_failures = 0
        while True:
            if options.get("drain_file") and Path(options["drain_file"]).exists():
                registration.status = "offline"
                registration.save(update_fields=["status"])
                self.stdout.write("Worker drained; no further jobs will be claimed.")
                return
            try:
                heartbeat_worker(worker_id)
                job = process_next_job(worker_id=worker_id)
                database_failures = 0
            except DatabaseError as exc:
                close_old_connections()
                database_failures += 1
                if database_failures >= _MAX_DATABASE_RETRIES:
                    raise CommandError(
                        "Worker database connection failed after bounded reconnect attempts; the service should restart."
                    ) from exc
                ceiling = min(_MAX_DATABASE_RETRY_DELAY, 2 ** (database_failures - 1))
                delay = random.uniform(0, ceiling)
                self.stderr.write("Worker database operation failed; retrying the control-plane connection.")
                time.sleep(delay)
                continue
            if job:
                self.stdout.write(f"Processed {job[0]} job {job[1]}")
            elif options["once"]:
                return
            else:
                time.sleep(poll_interval)

    def _verify_running_worker(self, expected_revision: str) -> None:
        close_old_connections()
        try:
            connection.ensure_connection()
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
            restricted_auth_table_access = self._verify_restricted_database_access()
        except DatabaseError as exc:
            raise CommandError("Worker database connectivity check failed.") from exc
        from apps.securewise.runtime.worker_images import runtime_image_status
        from apps.securewise.services.url_security import url_egress_enforced

        live_runtime = runtime_image_status()
        live_egress_proof_fresh = url_egress_enforced()

        now = timezone.now()
        registrations = SecureWiseWorkerRegistration.objects.filter(
            worker_id__startswith=f"{socket.gethostname()}-",
            status="online",
            last_seen_at__gte=now - timedelta(seconds=_WORKER_HEARTBEAT_MAX_AGE_SECONDS),
        ).order_by("-last_seen_at")
        selected = None
        for registration in registrations:
            metrics = registration.metrics if isinstance(registration.metrics, dict) else {}
            if expected_revision and metrics.get("worker_revision") != expected_revision:
                continue
            selected = registration
            break
        if selected is None:
            if expected_revision:
                raise CommandError("No fresh worker registration reports the expected deployed revision.")
            raise CommandError("No fresh worker registration was found for this host.")

        selected_metrics = selected.metrics if isinstance(selected.metrics, dict) else {}
        reported_fingerprint = selected_metrics.get("encryption_key_fingerprint")
        try:
            encryption_compatible = isinstance(reported_fingerprint, str) and secrets.compare_digest(
                reported_fingerprint,
                securewise_encryption_key_fingerprint(),
            )
        except (TypeError, ValueError):
            encryption_compatible = False
        if not encryption_compatible:
            raise CommandError("Worker credential-encryption compatibility could not be verified.")

        self._validate_running_worker_runtime(selected, live_runtime, live_egress_proof_fresh)
        self._write_health_report(
            selected,
            database_connected=True,
            restricted_auth_table_access=restricted_auth_table_access,
            jobs_claimed=0,
            heartbeat_age_seconds=max(0, int((now - selected.last_seen_at).total_seconds())),
            active_worker_count=registrations.count(),
            credential_encryption_compatible=True,
            live_runtime=live_runtime,
            live_egress_proof_fresh=live_egress_proof_fresh,
        )

    def _validate_running_worker_runtime(
        self,
        registration,
        live_runtime: dict[str, bool],
        live_egress_proof_fresh: bool,
    ) -> None:
        metrics = registration.metrics if isinstance(registration.metrics, dict) else {}
        configuration = metrics.get("runtime_configuration", {})
        if not isinstance(configuration, dict):
            raise CommandError("Worker runtime configuration could not be verified.")
        capabilities = set(registration.capabilities or ())
        isolation = {"docker_rootless"} if live_runtime.get("docker_rootless") is True else set()
        images = {
            "api_request_runner": live_runtime.get("api_request_runner") is True,
            "playwright": live_runtime.get("playwright") is True,
        }

        if configuration.get("authenticated_api") is True and "autopentest_authenticated_api" not in capabilities:
            raise CommandError("Authenticated API runtime is configured but not advertised as ready.")
        if configuration.get("browser") is True and "playwright" not in capabilities:
            raise CommandError("Browser runtime is configured but Playwright is not advertised as ready.")
        if "autopentest_authenticated_api" in capabilities and (
            not images["api_request_runner"] or "docker_rootless" not in isolation
        ):
            raise CommandError("Authenticated API capability lacks its image or rootless Docker.")
        if "playwright" in capabilities and (not images["playwright"] or "docker_rootless" not in isolation):
            raise CommandError("Browser capability lacks its image or rootless Docker.")
        if "url_egress_restricted" in capabilities and not live_egress_proof_fresh:
            raise CommandError("URL assessment capability lacks a fresh host egress proof.")

    def _write_health_report(
        self,
        registration,
        *,
        database_connected: bool,
        jobs_claimed: int,
        heartbeat_age_seconds: int = 0,
        active_worker_count: int | None = None,
        credential_encryption_compatible: bool | None = None,
        restricted_auth_table_access: str = "not_checked",
        live_runtime: dict[str, bool] | None = None,
        live_egress_proof_fresh: bool | None = None,
    ) -> None:
        metrics = registration.metrics if isinstance(registration.metrics, dict) else {}
        runtime_images = (
            {
                "api_request_runner": live_runtime.get("api_request_runner") is True,
                "playwright": live_runtime.get("playwright") is True,
            }
            if live_runtime is not None
            else metrics.get("runtime_images", {})
        )
        docker_available = (
            live_runtime.get("docker_available") is True
            if live_runtime is not None
            else bool(metrics.get("docker_available"))
        )
        isolation_capabilities = (
            ("docker_rootless",)
            if live_runtime is not None and live_runtime.get("docker_rootless") is True
            else metrics.get("isolation_capabilities", ())
        )
        report = {
            "database_connected": database_connected,
            "restricted_auth_table_access": restricted_auth_table_access,
            "heartbeat_age_seconds": heartbeat_age_seconds,
            "active_worker_count": active_worker_count,
            "credential_encryption_compatible": credential_encryption_compatible,
            "jobs_claimed": jobs_claimed,
            "worker_profile": metrics.get("worker_profile", "unknown"),
            "worker_revision": metrics.get("worker_revision", "unknown"),
            "capabilities": sorted(registration.capabilities or ()),
            "runtime_images": runtime_images,
            "runtime_configuration": metrics.get("runtime_configuration", {}),
            "docker_available": docker_available,
            "isolation_capabilities": sorted(isolation_capabilities),
            "host_egress_proof_fresh": (
                live_egress_proof_fresh
                if live_egress_proof_fresh is not None
                else bool(metrics.get("host_egress_proof_fresh"))
            ),
            "scanner_availability": metrics.get("scanner_availability", {}),
        }
        self.stdout.write(f"SECUREWISE_WORKER_HEALTH={json.dumps(report, sort_keys=True)}")

    def _verify_restricted_database_access(self) -> str:
        if connection.vendor != "postgresql":
            return "not_applicable"
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT
                    to_regclass('auth_user') IS NOT NULL,
                    has_table_privilege(current_user, 'auth_user', 'SELECT')
                    OR has_table_privilege(current_user, 'auth_user', 'INSERT')
                    OR has_table_privilege(current_user, 'auth_user', 'UPDATE')
                    OR has_table_privilege(current_user, 'auth_user', 'DELETE')
                    OR has_table_privilege(current_user, 'auth_user', 'TRUNCATE')
                    OR has_table_privilege(current_user, 'auth_user', 'REFERENCES')
                    OR has_table_privilege(current_user, 'auth_user', 'TRIGGER')
                """
            )
            auth_table_exists, has_auth_table_access = cursor.fetchone()
        if auth_table_exists is not True:
            raise CommandError("Worker database auth_user table permissions could not be verified.")
        if has_auth_table_access is not False:
            raise CommandError("Worker database role has unexpected privileges on auth_user.")
        return "verified"
