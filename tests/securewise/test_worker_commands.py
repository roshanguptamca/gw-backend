import argparse
import json
import socket
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

from django.core.management.base import CommandError
from django.db import DatabaseError
from django.utils import timezone

import pytest

from apps.securewise.management.commands import securewise_runtime_digest, securewise_worker
from apps.securewise.models import SecureWiseWorkerRegistration, securewise_encryption_key_fingerprint
from apps.securewise.runtime import worker_images


@pytest.fixture(autouse=True)
def isolate_worker_process_group_mock(monkeypatch):
    monkeypatch.setattr(securewise_worker, "isolate_worker_process_group", lambda: 1)


def test_digest_command_reports_exact_repository_digest(monkeypatch, tmp_path):
    digest = Mock(return_value="a" * 64)
    monkeypatch.setattr(securewise_runtime_digest, "repository_tree_sha256", digest)
    output = StringIO()
    command = securewise_runtime_digest.Command(stdout=output, stderr=StringIO())
    parser = argparse.ArgumentParser()
    command.add_arguments(parser)
    command.handle(**vars(parser.parse_args([str(tmp_path)])))
    digest.assert_called_once_with(str(tmp_path))
    assert output.getvalue().strip() == "a" * 64


@pytest.mark.parametrize("error", [OSError("unreadable repository"), ValueError("unsafe repository")])
def test_digest_command_exposes_validation_failures(monkeypatch, error):
    monkeypatch.setattr(securewise_runtime_digest, "repository_tree_sha256", Mock(side_effect=error))
    with pytest.raises(CommandError, match=str(error)):
        securewise_runtime_digest.Command(stdout=StringIO(), stderr=StringIO()).handle(repository_path="/synthetic")


def test_worker_command_rejects_nonpositive_poll_interval():
    with pytest.raises(CommandError, match="greater than zero"):
        securewise_worker.Command(stdout=StringIO(), stderr=StringIO()).handle(poll_interval=0)


def test_stale_lease_recovery_requires_worker_and_runtime_confirmation(monkeypatch):
    recovery = Mock(return_value=True)
    monkeypatch.setattr(securewise_worker, "recover_stale_execution_lease", recovery)
    command = securewise_worker.Command(stdout=StringIO(), stderr=StringIO())
    options = {
        "poll_interval": 2,
        "check_connectivity": False,
        "verify_running": False,
        "expected_revision": "",
        "recover_stale_lease": True,
    }

    with pytest.raises(CommandError, match="requires --confirm-worker-stopped"):
        command.handle(**options, confirm_worker_stopped=False, confirm_runtime_terminated=False)

    with pytest.raises(CommandError, match="requires --confirm-runtime-terminated"):
        command.handle(**options, confirm_worker_stopped=True, confirm_runtime_terminated=False)

    command.handle(**options, confirm_worker_stopped=True, confirm_runtime_terminated=True)
    recovery.assert_called_once_with(
        confirmed_worker_stopped=True,
        confirmed_runtime_terminated=True,
    )


def test_worker_command_retries_database_connection_without_retrying_a_job(monkeypatch):
    registration = Mock(capabilities=["sast"])
    register = Mock(return_value=registration)
    heartbeat = Mock(side_effect=[DatabaseError("transient"), None])
    process = Mock(return_value=None)
    sleep = Mock()
    monkeypatch.setattr(securewise_worker, "register_worker", register)
    monkeypatch.setattr(securewise_worker, "heartbeat_worker", heartbeat)
    monkeypatch.setattr(securewise_worker, "process_next_job", process)
    monkeypatch.setattr(securewise_worker.time, "sleep", sleep)
    monkeypatch.setattr(securewise_worker, "close_old_connections", Mock())

    securewise_worker.Command(stdout=StringIO(), stderr=StringIO()).handle(
        poll_interval=1, check_connectivity=False, worker_id="reconnecting", once=True
    )

    assert heartbeat.call_count == 2
    assert process.call_count == 1
    assert sleep.call_count == 1


@pytest.mark.django_db
def test_verify_running_reports_revision_and_sanitized_readiness(monkeypatch):
    revision = "a" * 40
    monkeypatch.setattr(
        worker_images,
        "runtime_image_status",
        lambda: {
            "docker_available": True,
            "docker_rootless": True,
            "api_request_runner": True,
            "playwright": False,
        },
    )
    SecureWiseWorkerRegistration.objects.create(
        worker_id=f"{socket.gethostname()}-1234-synthetic",
        capabilities=["autopentest_authenticated_api", "docker_daemon"],
        metrics={
            "worker_profile": "autopentest_api",
            "worker_revision": revision,
            "encryption_key_fingerprint": securewise_encryption_key_fingerprint(),
            "runtime_images": {"api_request_runner": False, "playwright": True},
            "runtime_configuration": {"authenticated_api": True, "browser": False},
            "docker_available": True,
            "isolation_capabilities": ["docker_rootless"],
        },
        status="online",
        last_seen_at=timezone.now(),
    )
    output = StringIO()

    securewise_worker.Command(stdout=output, stderr=StringIO()).handle(
        poll_interval=1,
        check_connectivity=False,
        verify_running=True,
        expected_revision=revision,
    )

    report_text = output.getvalue().strip().removeprefix("SECUREWISE_WORKER_HEALTH=")
    report = json.loads(report_text)
    assert report["worker_revision"] == revision
    assert report["database_connected"] is True
    assert report["runtime_images"] == {"api_request_runner": True, "playwright": False}
    assert "1234-synthetic" not in output.getvalue()


def test_verify_running_rejects_configured_runtime_without_capability():
    registration = SimpleNamespace(
        capabilities=[],
        metrics={"runtime_configuration": {"authenticated_api": True, "browser": False}},
    )

    with pytest.raises(CommandError, match="configured but not advertised"):
        securewise_worker.Command(stdout=StringIO(), stderr=StringIO())._validate_running_worker_runtime(
            registration,
            {
                "docker_available": True,
                "docker_rootless": True,
                "api_request_runner": False,
                "playwright": False,
            },
            False,
        )


def test_verify_running_rejects_missing_live_runtime_image():
    registration = SimpleNamespace(
        capabilities=["playwright"],
        metrics={"runtime_configuration": {"authenticated_api": False, "browser": True}},
    )

    with pytest.raises(CommandError, match="Browser capability lacks its image"):
        securewise_worker.Command(stdout=StringIO(), stderr=StringIO())._validate_running_worker_runtime(
            registration,
            {
                "docker_available": True,
                "docker_rootless": True,
                "api_request_runner": False,
                "playwright": False,
            },
            False,
        )


def test_connectivity_probe_never_claims_a_job(monkeypatch):
    register = Mock(return_value=Mock(capabilities=[]))
    heartbeat, process = Mock(), Mock()
    monkeypatch.setattr(securewise_worker, "register_worker", register)
    monkeypatch.setattr(securewise_worker, "heartbeat_worker", heartbeat)
    monkeypatch.setattr(securewise_worker, "process_next_job", process)
    output = StringIO()
    securewise_worker.Command(stdout=output, stderr=StringIO()).handle(
        poll_interval=1, check_connectivity=True, worker_id="synthetic-worker", once=False
    )
    worker_id = register.call_args.args[0]
    assert worker_id.startswith("synthetic-worker-probe-")
    assert register.call_args.kwargs == {"status": "offline"}
    heartbeat.assert_called_once_with(worker_id, include_offline=True)
    process.assert_not_called()
    assert "no jobs were claimed" in output.getvalue()
    assert "SECUREWISE_WORKER_HEALTH=" in output.getvalue()


def test_worker_poll_reports_jobs_and_sleeps_only_when_idle(monkeypatch):
    register = Mock(return_value=Mock(capabilities=["sast"]))
    process = Mock(side_effect=[("scan", "synthetic-job"), None, KeyboardInterrupt()])
    sleep = Mock()
    monkeypatch.setattr(securewise_worker, "register_worker", register)
    monkeypatch.setattr(securewise_worker, "heartbeat_worker", Mock())
    monkeypatch.setattr(securewise_worker, "process_next_job", process)
    monkeypatch.setattr(securewise_worker.time, "sleep", sleep)
    output = StringIO()
    with pytest.raises(KeyboardInterrupt):
        securewise_worker.Command(stdout=output, stderr=StringIO()).handle(
            poll_interval=3, check_connectivity=False, worker_id="synthetic-worker", once=False
        )
    sleep.assert_called_once_with(3)
    assert "Processed scan job synthetic-job" in output.getvalue()


def test_drain_stops_before_claiming_and_marks_worker_offline(monkeypatch, tmp_path):
    registration = Mock(capabilities=["sast"])
    process = Mock()
    monkeypatch.setattr(securewise_worker, "register_worker", Mock(return_value=registration))
    monkeypatch.setattr(securewise_worker, "process_next_job", process)
    drain_file = tmp_path / "drain"
    drain_file.touch()
    securewise_worker.Command(stdout=StringIO(), stderr=StringIO()).handle(
        poll_interval=1, check_connectivity=False, worker_id="synthetic", once=False, drain_file=str(drain_file)
    )
    process.assert_not_called()
    assert registration.status == "offline"
    registration.save.assert_called_once_with(update_fields=["status"])


def test_drain_finishes_current_job_without_claiming_another(monkeypatch, tmp_path):
    registration = Mock(capabilities=["sast"])
    drain_file = tmp_path / "drain"

    def finish_job(**kwargs):
        drain_file.touch()
        return "scan", "synthetic-job"

    process = Mock(side_effect=finish_job)
    monkeypatch.setattr(securewise_worker, "register_worker", Mock(return_value=registration))
    monkeypatch.setattr(securewise_worker, "heartbeat_worker", Mock())
    monkeypatch.setattr(securewise_worker, "process_next_job", process)
    output = StringIO()
    securewise_worker.Command(stdout=output, stderr=StringIO()).handle(
        poll_interval=1, check_connectivity=False, worker_id="synthetic", once=False, drain_file=str(drain_file)
    )
    process.assert_called_once()
    assert "Processed scan job synthetic-job" in output.getvalue()
    assert registration.status == "offline"
