from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace

from django.db import connection
from django.utils import timezone

import pytest

from apps.securewise.models import (
    SecureWiseAssessmentRuntime,
    SecureWiseExecutionLease,
    SecureWiseMembership,
    SecureWiseOrganization,
    SecureWiseProject,
    SecureWiseScan,
    SecureWiseWorkerRegistration,
)
from apps.securewise.runtime import docker_runner
from apps.securewise.runtime.assessment_runtime import assessment_runtime_context, docker_assessment_labels
from apps.securewise.services import url_security
from apps.securewise.services.runners import (
    discover_runner_capabilities,
    runner_fleet_summary,
    select_runner,
    worker_supports_scan,
)
from apps.securewise.services.worker import (
    begin_global_queue_drain,
    claim_next_job,
    global_queue_is_idle,
    heartbeat_worker,
    recover_stale_execution_lease,
    release_worker_job,
    resume_global_queue,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def queued_scan(django_user_model):
    user = django_user_model.objects.create_user(username="runner_owner")
    organization = SecureWiseOrganization.objects.create(name="Runner Org", slug="runner-org", owner=user)
    SecureWiseMembership.objects.create(organization=organization, user=user, role="owner")
    project = SecureWiseProject.objects.create(
        organization=organization,
        name="Runner Project",
        slug="runner-project",
        created_by=user,
    )
    return SecureWiseScan.objects.create(
        organization=organization,
        project=project,
        scan_type="sast",
        status="queued",
        triggered_by=user,
    )


@pytest.mark.parametrize("architecture", ["arm64", "amd64"])
def test_runner_selection_is_provider_neutral_and_architecture_aware(queued_scan, architecture):
    registration = SecureWiseWorkerRegistration.objects.create(
        worker_id=f"provider-{architecture}",
        capabilities=["sast"],
        metrics={"runner_type": "linux_worker", "provider": "self_hosted", "architecture": architecture},
        status="online",
        last_seen_at=timezone.now(),
    )

    selection = select_runner(queued_scan)

    assert selection.available
    assert selection.worker_id == registration.worker_id
    assert worker_supports_scan(registration, queued_scan)[0]


def test_runner_selection_never_falls_back_when_capability_is_missing(queued_scan):
    SecureWiseWorkerRegistration.objects.create(
        worker_id="secrets-only",
        capabilities=["secrets"],
        metrics={"architecture": "amd64"},
        status="online",
        last_seen_at=timezone.now(),
    )

    selection = select_runner(queued_scan)

    assert not selection.available
    assert "lacks required capabilities: sast" in selection.blocked_reason


def test_url_selection_requires_registered_egress_capability(queued_scan, monkeypatch):
    queued_scan.scan_type = "dast"
    queued_scan.target_url = "https://authorized.example/"
    SecureWiseWorkerRegistration.objects.create(
        worker_id="no-egress-capability",
        capabilities=["dast"],
        metrics={"architecture": "amd64"},
        status="online",
        last_seen_at=timezone.now(),
    )

    selection = select_runner(queued_scan)

    assert not selection.available
    assert "url_egress_restricted" in selection.blocked_reason


def test_control_plane_selection_trusts_registration_but_worker_claim_needs_local_proof(queued_scan, monkeypatch):
    queued_scan.scan_type = "dast"
    queued_scan.target_url = "https://authorized.example/"
    registration = SecureWiseWorkerRegistration.objects.create(
        worker_id="declared-egress",
        capabilities=["dast", "url_egress_restricted"],
        metrics={"architecture": "amd64"},
        status="online",
        last_seen_at=timezone.now(),
    )
    monkeypatch.setattr(url_security, "url_egress_enforced", lambda: False)

    assert select_runner(queued_scan).available
    supported, reason = worker_supports_scan(registration, queued_scan)
    assert not supported
    assert "host egress verification is unavailable" in reason


def test_worker_slot_allows_only_one_active_job(queued_scan):
    registration = SecureWiseWorkerRegistration.objects.create(
        worker_id="single-slot",
        capabilities=["sast"],
        metrics={"architecture": "amd64"},
        status="online",
        last_seen_at=timezone.now(),
    )

    assert claim_next_job("single-slot") == ("scan", str(queued_scan.id))
    registration.refresh_from_db()
    assert registration.active_job_id == str(queued_scan.id)
    assert claim_next_job("single-slot") is None

    queued_scan.status = "completed"
    queued_scan.save(update_fields=("status",))
    lease = SecureWiseExecutionLease.objects.get(key="global")
    assert release_worker_job("single-slot", str(queued_scan.id), lease.fencing_token)
    registration.refresh_from_db()
    assert registration.active_job_id == ""


def test_global_queue_slot_serializes_different_workers(queued_scan):
    if os.environ.get("SECUREWISE_REQUIRE_POSTGRESQL_TEST") == "1":
        assert connection.vendor == "postgresql"

    next_scan = SecureWiseScan.objects.create(
        organization=queued_scan.organization,
        project=queued_scan.project,
        scan_type="sast",
        status="queued",
        triggered_by=queued_scan.triggered_by,
    )
    first_worker = SecureWiseWorkerRegistration.objects.create(
        worker_id="global-slot-first",
        capabilities=["sast"],
        metrics={"architecture": "amd64"},
        status="online",
        last_seen_at=timezone.now(),
    )
    second_worker = SecureWiseWorkerRegistration.objects.create(
        worker_id="global-slot-second",
        capabilities=["sast"],
        metrics={"architecture": "amd64"},
        status="online",
        last_seen_at=timezone.now(),
    )

    first_claim = claim_next_job(first_worker.worker_id)
    assert first_claim == ("scan", str(queued_scan.id))
    lease = SecureWiseExecutionLease.objects.get(key="global")
    assert lease.job_id == str(queued_scan.id)
    assert lease.worker_id == first_worker.worker_id
    assert len(lease.fencing_token) == 64
    assert claim_next_job(second_worker.worker_id) is None

    queued_scan.status = "completed"
    queued_scan.save(update_fields=("status",))
    assert release_worker_job(first_worker.worker_id, str(queued_scan.id), lease.fencing_token)

    assert claim_next_job(second_worker.worker_id) == ("scan", str(next_scan.id))


@pytest.mark.django_db(transaction=True)
def test_two_workers_starting_together_claim_at_most_one_assessment(queued_scan):
    if os.environ.get("SECUREWISE_REQUIRE_POSTGRESQL_TEST") == "1":
        assert connection.vendor == "postgresql"

    next_scan = SecureWiseScan.objects.create(
        organization=queued_scan.organization,
        project=queued_scan.project,
        scan_type="sast",
        status="queued",
        triggered_by=queued_scan.triggered_by,
    )
    workers = [
        SecureWiseWorkerRegistration.objects.create(
            worker_id=f"simultaneous-{index}",
            capabilities=["sast"],
            metrics={"architecture": "amd64"},
            status="online",
            last_seen_at=timezone.now(),
        )
        for index in range(2)
    ]
    start = threading.Barrier(2)

    def claim(worker_id):
        from django.db import close_old_connections

        close_old_connections()
        start.wait()
        result = claim_next_job(worker_id)
        close_old_connections()
        return result

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(claim, [worker.worker_id for worker in workers]))

    assert sum(result is not None for result in results) == 1
    assert SecureWiseExecutionLease.objects.get(key="global").job_id in {
        str(queued_scan.id),
        str(next_scan.id),
    }


def test_expired_heartbeat_does_not_recover_while_runtime_is_active(queued_scan, monkeypatch):
    stale_at = timezone.now() - timedelta(minutes=5)
    queued_scan.status = "running_sast"
    queued_scan.worker_claimed_at = stale_at
    queued_scan.save(update_fields=("status", "worker_claimed_at"))
    SecureWiseExecutionLease.objects.create(
        key="global",
        job_id=str(queued_scan.id),
        job_type="scan",
        worker_id="runtime-owner",
        fencing_token="a" * 64,
        acquired_at=stale_at,
        heartbeat_at=stale_at,
    )
    registration = SecureWiseWorkerRegistration.objects.create(
        worker_id="runtime-owner",
        capabilities=["sast", "docker_runtime"],
        metrics={"docker_available": True, "worker_pid": 123},
        status="offline",
        last_seen_at=stale_at,
        active_job_id=str(queued_scan.id),
        active_job_type="scan",
        active_job_started_at=stale_at,
    )
    monkeypatch.setattr("apps.securewise.services.worker._worker_process_terminated", lambda owner: True)
    monkeypatch.setattr("apps.securewise.services.worker._assessment_runtime_terminated", lambda owner, job: False)

    with pytest.raises(ValueError, match="runtime termination could not be verified"):
        recover_stale_execution_lease(
            confirmed_worker_stopped=True,
            confirmed_runtime_terminated=True,
        )

    queued_scan.refresh_from_db()
    assert queued_scan.status == "running_sast"
    assert SecureWiseExecutionLease.objects.get(key="global").worker_id == registration.worker_id


def test_surviving_zap_container_blocks_stale_lease_recovery(queued_scan, monkeypatch):
    from apps.securewise.runtime import docker_runner

    stale_at = timezone.now() - timedelta(minutes=5)
    queued_scan.status = "running_dast"
    queued_scan.worker_claimed_at = stale_at
    queued_scan.save(update_fields=("status", "worker_claimed_at"))
    SecureWiseExecutionLease.objects.create(
        key="global",
        job_id=str(queued_scan.id),
        job_type="scan",
        worker_id="zap-owner",
        fencing_token="c" * 64,
        acquired_at=stale_at,
        heartbeat_at=stale_at,
    )
    SecureWiseWorkerRegistration.objects.create(
        worker_id="zap-owner",
        capabilities=["dast", "docker_runtime"],
        metrics={"docker_available": True, "worker_pid": 123},
        status="offline",
        last_seen_at=stale_at,
        active_job_id=str(queued_scan.id),
        active_job_type="scan",
        active_job_started_at=stale_at,
    )
    monkeypatch.setattr("apps.securewise.services.worker._worker_process_terminated", lambda owner: True)
    monkeypatch.setattr(docker_runner, "is_docker_daemon_available", lambda: (True, ""))

    def docker_ps(command, **_kwargs):
        matching_label = f"label=com.securewise.job-id={queued_scan.id}"
        output = "zap-container-id" if matching_label in command else ""
        return SimpleNamespace(returncode=0, stdout=output, stderr="")

    monkeypatch.setattr(docker_runner.subprocess, "run", docker_ps)

    with pytest.raises(ValueError, match="runtime termination could not be verified"):
        recover_stale_execution_lease(
            confirmed_worker_stopped=True,
            confirmed_runtime_terminated=True,
        )

    assert SecureWiseExecutionLease.objects.get(key="global").job_id == str(queued_scan.id)


def test_recovery_refuses_a_worker_that_is_still_running(queued_scan, monkeypatch):
    stale_at = timezone.now() - timedelta(minutes=5)
    queued_scan.status = "running_sast"
    queued_scan.worker_claimed_at = stale_at
    queued_scan.save(update_fields=("status", "worker_claimed_at"))
    SecureWiseExecutionLease.objects.create(
        key="global",
        job_id=str(queued_scan.id),
        job_type="scan",
        worker_id="live-owner",
        fencing_token="b" * 64,
        acquired_at=stale_at,
        heartbeat_at=stale_at,
    )
    SecureWiseWorkerRegistration.objects.create(
        worker_id="live-owner",
        capabilities=["sast"],
        metrics={"worker_pid": 123},
        status="offline",
        last_seen_at=stale_at,
        active_job_id=str(queued_scan.id),
        active_job_type="scan",
        active_job_started_at=stale_at,
    )
    monkeypatch.setattr("apps.securewise.services.worker._worker_process_terminated", lambda owner: False)

    with pytest.raises(ValueError, match="owner process is still active"):
        recover_stale_execution_lease(
            confirmed_worker_stopped=True,
            confirmed_runtime_terminated=True,
        )

    assert SecureWiseExecutionLease.objects.get(key="global").job_id == str(queued_scan.id)


def test_worker_termination_check_distinguishes_dead_reused_and_live_pids(monkeypatch):
    from apps.securewise.runtime import assessment_runtime
    from apps.securewise.services import worker

    registration = SimpleNamespace(
        metrics={
            "worker_pid": 123,
            "worker_hostname": "worker-host",
            "worker_process_start_ticks": 10,
            "worker_process_group_id": 456,
            "worker_container_id": "",
        }
    )
    monkeypatch.setattr(worker.socket, "gethostname", lambda: "worker-host")
    monkeypatch.setattr(worker.os, "kill", lambda pid, signal: None)
    monkeypatch.setattr(worker, "_process_start_ticks", lambda pid: 11)
    monkeypatch.setattr(assessment_runtime, "process_group_is_terminated", lambda group_id: True)
    assert worker._worker_process_terminated(registration) is True

    monkeypatch.setattr(worker, "_process_start_ticks", lambda pid: 10)
    assert worker._worker_process_terminated(registration) is False

    def missing_process(pid, signal):
        raise ProcessLookupError

    monkeypatch.setattr(worker.os, "kill", missing_process)
    assert worker._worker_process_terminated(registration) is True


def test_global_queue_drain_blocks_claims_until_explicit_resume(queued_scan):
    worker = SecureWiseWorkerRegistration.objects.create(
        worker_id="maintenance-worker",
        capabilities=["sast"],
        metrics={"architecture": "amd64"},
        status="online",
        last_seen_at=timezone.now(),
    )
    begin_global_queue_drain(timeout_seconds=2, poll_interval=0.01)

    lease = SecureWiseExecutionLease.objects.get(key="global")
    worker.refresh_from_db()
    assert lease.maintenance_mode is True
    assert worker.status == "draining"
    assert global_queue_is_idle()
    assert claim_next_job(worker.worker_id) is None

    resume_global_queue()
    lease.refresh_from_db()
    assert lease.maintenance_mode is False


@pytest.mark.parametrize("status", ["starting", "running", "unknown"])
def test_global_queue_drain_fails_closed_for_unfinished_runtime(queued_scan, status):
    runtime = SecureWiseAssessmentRuntime.objects.create(
        job_type="scan",
        job_id=str(queued_scan.id),
        worker_id="runtime-owner",
        fencing_token="test-token",
        runtime_type="process",
        status=status,
    )
    with pytest.raises(TimeoutError, match="did not become idle"):
        begin_global_queue_drain(timeout_seconds=0.01, poll_interval=0.001)
    assert SecureWiseExecutionLease.objects.get(key="global").maintenance_mode is True
    with pytest.raises(ValueError, match="Active assessment state"):
        resume_global_queue()
    runtime.status = "completed"
    runtime.save(update_fields=("status",))
    assert global_queue_is_idle()


def test_assessment_runtime_container_is_labeled_for_recovery(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout="container-id", stderr="")

    monkeypatch.setattr(docker_runner.subprocess, "run", run)
    started, _container, _error = docker_runner.run_container(
        "fixture:latest",
        9000,
        3000,
        assessment_job_id="fixture-job-id",
    )

    assert started
    command = calls[0]
    assert command[command.index("--label") + 1] == "com.securewise.assessment=true"
    assert "com.securewise.job-id=fixture-job-id" in command
    assert "--memory" in command and "--cap-drop" in command


def test_subprocesses_are_registered_with_worker_lease_and_fencing_token(queued_scan):
    worker = SecureWiseWorkerRegistration.objects.create(
        worker_id="tracked-process-worker",
        capabilities=["sast"],
        metrics={"architecture": "amd64"},
        status="online",
        last_seen_at=timezone.now(),
    )
    assert claim_next_job(worker.worker_id) == ("scan", str(queued_scan.id))
    fencing_token = SecureWiseExecutionLease.objects.get(key="global").fencing_token

    with assessment_runtime_context(
        job_type="scan",
        job_id=str(queued_scan.id),
        worker_id=worker.worker_id,
        execution_lease_id="global",
        fencing_token=fencing_token,
    ):
        labels = docker_assessment_labels(str(queued_scan.id))
        result = subprocess.run(
            [sys.executable, "-c", "print('fixture')"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )

    runtime = SecureWiseAssessmentRuntime.objects.get(job_id=str(queued_scan.id))
    assert result.stdout.strip() == "fixture"
    assert runtime.worker_id == worker.worker_id
    assert runtime.execution_lease_id == "global"
    assert runtime.fencing_token == fencing_token
    assert runtime.process_group_id == runtime.pid
    assert runtime.status in {"running", "completed"}
    assert "com.securewise.job-id=" + str(queued_scan.id) in labels
    assert "com.securewise.worker-id=" + worker.worker_id in labels
    assert "com.securewise.execution-lease-id=global" in labels
    assert "com.securewise.fencing-token=" + fencing_token in labels


def test_surviving_scanner_child_process_blocks_stale_lease_recovery(queued_scan, monkeypatch):
    stale_at = timezone.now() - timedelta(minutes=5)
    queued_scan.status = "running_sast"
    queued_scan.worker_claimed_at = stale_at
    queued_scan.save(update_fields=("status", "worker_claimed_at"))
    SecureWiseExecutionLease.objects.create(
        key="global",
        job_id=str(queued_scan.id),
        job_type="scan",
        worker_id="child-process-owner",
        fencing_token="d" * 64,
        acquired_at=stale_at,
        heartbeat_at=stale_at,
    )
    registration = SecureWiseWorkerRegistration.objects.create(
        worker_id="child-process-owner",
        capabilities=["sast"],
        metrics={"docker_available": False},
        status="offline",
        last_seen_at=stale_at,
        active_job_id=str(queued_scan.id),
        active_job_type="scan",
        active_job_started_at=stale_at,
    )
    monkeypatch.setattr("apps.securewise.services.worker._worker_process_terminated", lambda owner: True)
    process = None
    try:
        with assessment_runtime_context(
            job_type="scan",
            job_id=str(queued_scan.id),
            worker_id=registration.worker_id,
            execution_lease_id="global",
            fencing_token="d" * 64,
        ):
            process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
        runtime = SecureWiseAssessmentRuntime.objects.get(job_id=str(queued_scan.id))
        assert runtime.process_group_id == process.pid

        with pytest.raises(ValueError, match="runtime termination could not be verified"):
            recover_stale_execution_lease(
                confirmed_worker_stopped=True,
                confirmed_runtime_terminated=True,
            )
        assert SecureWiseExecutionLease.objects.get(key="global").job_id == str(queued_scan.id)
    finally:
        if process is not None and process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=5)


def test_incomplete_docker_build_record_fails_closed(queued_scan, monkeypatch):
    SecureWiseAssessmentRuntime.objects.create(
        job_type="scan",
        job_id=str(queued_scan.id),
        worker_id="unknown-build-worker",
        execution_lease_id="global",
        fencing_token="e" * 64,
        runtime_type="docker_build",
        runtime_name="docker",
        status="unknown",
    )
    registration = SecureWiseWorkerRegistration.objects.create(
        worker_id="unknown-build-worker",
        capabilities=["sast"],
        metrics={"docker_available": False},
        status="offline",
        last_seen_at=timezone.now() - timedelta(minutes=5),
        active_job_id=str(queued_scan.id),
        active_job_type="scan",
        active_job_started_at=timezone.now() - timedelta(minutes=5),
    )
    monkeypatch.setattr(docker_runner, "is_docker_daemon_available", lambda: (False, "unavailable"))

    from apps.securewise.services.worker import _assessment_runtime_terminated

    assert _assessment_runtime_terminated(registration, str(queued_scan.id)) is False


def test_container_recovery_matches_pinned_zap_image(monkeypatch):
    commands = []

    def fake_run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(docker_runner, "is_docker_daemon_available", lambda: (True, ""))
    monkeypatch.setattr(docker_runner.subprocess, "run", fake_run)

    assert docker_runner.running_securewise_assessment_containers("assessment-1") == []
    assert ["docker", "ps", "-q", "--filter", f"ancestor={docker_runner.ZAP_DOCKER_IMAGE}"] in commands


def test_global_queue_lease_requires_verified_stale_recovery(queued_scan, monkeypatch):
    stale_at = timezone.now() - timedelta(minutes=35)
    queued_scan.status = "running_sast"
    queued_scan.worker_claimed_at = stale_at
    queued_scan.save(update_fields=("status", "worker_claimed_at"))
    SecureWiseExecutionLease.objects.create(
        key="global",
        job_id=str(queued_scan.id),
        job_type="scan",
        worker_id="stale-global-worker",
        fencing_token="a" * 64,
        acquired_at=stale_at,
        heartbeat_at=stale_at,
    )
    SecureWiseWorkerRegistration.objects.create(
        worker_id="stale-global-worker",
        capabilities=["sast"],
        metrics={"architecture": "amd64"},
        status="offline",
        last_seen_at=stale_at,
        active_job_id=str(queued_scan.id),
        active_job_type="scan",
        active_job_started_at=stale_at,
    )
    replacement = SecureWiseWorkerRegistration.objects.create(
        worker_id="global-slot-replacement",
        capabilities=["sast"],
        metrics={"architecture": "amd64"},
        status="online",
        last_seen_at=timezone.now(),
    )
    other_active_worker = SecureWiseWorkerRegistration.objects.create(
        worker_id="other-active-worker",
        capabilities=["sast"],
        metrics={"architecture": "amd64"},
        status="online",
        last_seen_at=timezone.now(),
        active_job_id="other-job",
        active_job_type="scan",
        active_job_started_at=timezone.now(),
    )

    assert claim_next_job(replacement.worker_id) is None
    queued_scan.refresh_from_db()
    assert queued_scan.status == "running_sast"
    assert SecureWiseExecutionLease.objects.get(key="global").job_id == str(queued_scan.id)

    monkeypatch.setattr("apps.securewise.services.worker._worker_process_terminated", lambda registration: True)
    monkeypatch.setattr(
        "apps.securewise.services.worker._assessment_runtime_terminated", lambda registration, job_id: True
    )
    with pytest.raises(ValueError, match="live worker still reports an active job"):
        recover_stale_execution_lease(
            confirmed_worker_stopped=True,
            confirmed_runtime_terminated=True,
        )
    other_active_worker.status = "offline"
    other_active_worker.save(update_fields=("status",))
    assert recover_stale_execution_lease(
        confirmed_worker_stopped=True,
        confirmed_runtime_terminated=True,
    )
    lease = SecureWiseExecutionLease.objects.get(key="global")
    assert lease.job_id == ""
    assert claim_next_job(replacement.worker_id) is None


def test_stale_worker_fencing_token_cannot_release_current_job(queued_scan):
    worker = SecureWiseWorkerRegistration.objects.create(
        worker_id="fenced-release-worker",
        capabilities=["sast"],
        metrics={"architecture": "amd64"},
        status="online",
        last_seen_at=timezone.now(),
    )
    assert claim_next_job(worker.worker_id) == ("scan", str(queued_scan.id))
    lease = SecureWiseExecutionLease.objects.get(key="global")
    release_worker_job(worker.worker_id, str(queued_scan.id), "0" * 64)

    lease.refresh_from_db()
    assert lease.job_id == str(queued_scan.id)

    queued_scan.status = "completed"
    queued_scan.save(update_fields=("status",))
    assert release_worker_job(worker.worker_id, str(queued_scan.id), lease.fencing_token)
    lease.refresh_from_db()
    assert lease.job_id == ""


def test_worker_heartbeat_preserves_discovered_capabilities(monkeypatch):
    registration = SecureWiseWorkerRegistration.objects.create(
        worker_id="heartbeat-worker",
        capabilities=["sast", "url_egress_restricted"],
        metrics={
            "runner_type": "linux_worker",
            "architecture": "arm64",
            "scanner_versions": {"semgrep": "1.2.3"},
        },
        status="online",
        last_seen_at=timezone.now() - timedelta(minutes=1),
    )
    monkeypatch.setattr(
        "apps.securewise.services.worker.worker_resource_metrics",
        lambda: {"temp_disk_free_bytes": 100},
    )

    heartbeat_worker(registration.worker_id)

    registration.refresh_from_db()
    assert registration.capabilities == ["sast", "url_egress_restricted"]
    assert registration.metrics["runner_type"] == "linux_worker"
    assert registration.metrics["architecture"] == "arm64"
    assert registration.metrics["scanner_versions"] == {"semgrep": "1.2.3"}
    assert registration.metrics["temp_disk_free_bytes"] == 100
    assert registration.last_seen_at > timezone.now() - timedelta(seconds=5)


def test_stale_worker_claim_is_not_replayed_automatically(queued_scan):
    stale_at = timezone.now() - timedelta(minutes=35)
    queued_scan.status = "worker_claimed"
    queued_scan.worker_claimed_at = stale_at
    queued_scan.save(update_fields=["status", "worker_claimed_at"])
    SecureWiseWorkerRegistration.objects.create(
        worker_id="restarted-worker",
        capabilities=["sast"],
        metrics={"architecture": "amd64"},
        status="online",
        last_seen_at=timezone.now(),
        active_job_id=str(queued_scan.id),
        active_job_type="scan",
        active_job_started_at=stale_at,
    )

    assert claim_next_job("restarted-worker") is None
    queued_scan.refresh_from_db()
    assert queued_scan.status == "worker_claimed"


def test_stale_running_scan_fails_without_automatic_replay(queued_scan):
    queued_scan.status = "running_sast"
    queued_scan.worker_claimed_at = timezone.now() - timedelta(minutes=35)
    queued_scan.save(update_fields=["status", "worker_claimed_at"])
    SecureWiseWorkerRegistration.objects.create(
        worker_id="replacement-worker",
        capabilities=["sast"],
        metrics={"architecture": "amd64"},
        status="online",
        last_seen_at=timezone.now(),
    )

    assert claim_next_job("replacement-worker") is None

    queued_scan.refresh_from_db()
    assert queued_scan.status == "running_sast"
    assert queued_scan.error_message == ""


def test_same_worker_does_not_duplicate_a_recently_claimed_job(queued_scan):
    now = timezone.now()
    queued_scan.status = "worker_claimed"
    queued_scan.worker_claimed_at = now
    queued_scan.save(update_fields=["status", "worker_claimed_at"])
    SecureWiseWorkerRegistration.objects.create(
        worker_id="reconnecting-worker",
        capabilities=["sast"],
        metrics={"architecture": "amd64"},
        status="online",
        last_seen_at=now,
        active_job_id=str(queued_scan.id),
        active_job_type="scan",
        active_job_started_at=now,
    )

    assert claim_next_job("reconnecting-worker") is None


def test_fleet_summary_never_exposes_worker_ids_or_hostnames():
    SecureWiseWorkerRegistration.objects.create(
        worker_id="sensitive-hostname.example.internal",
        capabilities=["sast", "sca"],
        metrics={
            "runner_type": "linux_worker",
            "provider": "oracle",
            "architecture": "arm64",
            "scanner_versions": {"semgrep": "1.2.3"},
            "runtime_images": {"api_request_runner": True, "playwright": False},
            "runtime_configuration": {"authenticated_api": True, "browser": False},
            "worker_revision": "a" * 40,
        },
        status="online",
        last_seen_at=timezone.now(),
    )

    summary = runner_fleet_summary()

    assert len(summary) == 1
    assert summary[0]["runner_type"] == "linux_worker"
    assert summary[0]["architecture"] == "arm64"
    assert summary[0]["scanner_versions"] == {"semgrep": ["1.2.3"]}
    assert summary[0]["runtime_images"] == {"api_request_runner": [True], "playwright": [False]}
    assert summary[0]["runtime_configuration"] == {"authenticated_api": [True], "browser": [False]}
    assert summary[0]["worker_revisions"] == ["a" * 40]
    assert "sensitive-hostname.example.internal" not in str(summary)


@pytest.mark.parametrize(("machine", "architecture"), [("aarch64", "arm64"), ("x86_64", "amd64")])
def test_runner_capability_discovery_normalizes_supported_architectures(monkeypatch, machine, architecture):
    from apps.securewise.runtime import docker_runner
    from apps.securewise.services import runners

    monkeypatch.setattr(runners.platform, "machine", lambda: machine)
    monkeypatch.setattr(runners, "_memory_bytes", lambda: 12 * 1024**3)
    monkeypatch.setattr(runners, "_tool_version", lambda executable, arguments: "tool 1.0")
    monkeypatch.setattr(docker_runner, "is_docker_available", lambda: (False, "not installed"))

    capabilities = discover_runner_capabilities(runner_type="linux_worker")

    assert capabilities.architecture == architecture
    assert capabilities.available_memory_bytes == 12 * 1024**3
    assert capabilities.scanner_versions == {
        "semgrep": "tool 1.0",
        "trivy": "tool 1.0",
        "gitleaks": "tool 1.0",
        "zap": "tool 1.0",
    }
    assert not capabilities.docker_available
    assert "playwright" not in capabilities.capabilities


@pytest.mark.parametrize(
    ("docker_available", "rootless", "api_image_available", "configured", "expected"),
    [
        (False, False, False, True, False),
        (True, False, True, True, False),
        (True, True, False, True, False),
        (True, True, True, False, False),
        (True, True, True, True, True),
    ],
)
def test_authenticated_api_capability_requires_docker_and_request_image(
    monkeypatch, docker_available, rootless, api_image_available, configured, expected
):
    from apps.securewise.runtime import docker_runner
    from apps.securewise.services import runners

    monkeypatch.delenv("SECUREWISE_WORKER_PROFILE", raising=False)
    monkeypatch.setattr(runners, "_tool_version", lambda executable, arguments: "")
    monkeypatch.setattr(docker_runner, "is_docker_available", lambda: (docker_available, ""))
    monkeypatch.setattr(docker_runner, "is_docker_rootless", lambda: rootless)
    monkeypatch.setattr(runners, "autopentest_api_worker_configured", lambda: configured)
    monkeypatch.setattr(
        docker_runner,
        "is_docker_image_available",
        lambda image: image == docker_runner.API_REQUEST_RUNNER_IMAGE and api_image_available,
    )

    capabilities = discover_runner_capabilities()

    assert ("autopentest_authenticated_api" in capabilities.capabilities) is expected
    assert "autopentest_openapi_contract" in capabilities.capabilities


@pytest.mark.parametrize(
    ("rootless", "configured", "image_available", "expected"),
    [(False, True, True, False), (True, False, True, False), (True, True, False, False), (True, True, True, True)],
)
def test_playwright_capability_requires_rootless_configured_runtime(
    monkeypatch, rootless, configured, image_available, expected
):
    from apps.securewise.runtime import docker_runner
    from apps.securewise.services import runners

    monkeypatch.delenv("SECUREWISE_WORKER_PROFILE", raising=False)
    monkeypatch.setattr(runners, "_tool_version", lambda executable, arguments: "")
    monkeypatch.setattr(docker_runner, "is_docker_available", lambda: (True, ""))
    monkeypatch.setattr(docker_runner, "is_docker_rootless", lambda: rootless)
    monkeypatch.setattr(
        docker_runner,
        "is_docker_image_available",
        lambda image: image == "securewise-playwright:1.57.0" and image_available,
    )
    monkeypatch.setattr(runners, "browser_worker_configured", lambda: configured)

    capabilities = discover_runner_capabilities()

    assert ("playwright" in capabilities.capabilities) is expected
    assert capabilities.runtime_images["playwright"] is image_available
    assert capabilities.worker_revision == "unknown" or len(capabilities.worker_revision) == 40


def test_worker_selection_ignores_cloud_provider_label(queued_scan):
    for worker_id, provider in (("a-oracle", "oracle"), ("b-aws", "aws")):
        SecureWiseWorkerRegistration.objects.create(
            worker_id=worker_id,
            capabilities=["sast"],
            metrics={"runner_type": "linux_worker", "provider": provider, "architecture": "amd64"},
            status="online",
            last_seen_at=timezone.now(),
        )

    selection = select_runner(queued_scan)

    assert selection.worker_id == "a-oracle"
