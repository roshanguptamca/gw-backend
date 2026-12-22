from __future__ import annotations

import contextvars
import logging
import os
import signal
import subprocess
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterator

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AssessmentRuntimeIdentity:
    job_type: str
    job_id: str
    worker_id: str
    execution_lease_id: str
    fencing_token: str


_runtime_identity: contextvars.ContextVar[AssessmentRuntimeIdentity | None] = contextvars.ContextVar(
    "securewise_assessment_runtime_identity",
    default=None,
)


def current_runtime_identity() -> AssessmentRuntimeIdentity | None:
    return _runtime_identity.get()


def docker_assessment_labels(assessment_job_id: str = "") -> list[str]:
    identity = current_runtime_identity()
    labels = ["--label", "com.securewise.assessment=true"] if identity is not None or assessment_job_id else []
    if identity is not None and assessment_job_id and assessment_job_id != identity.job_id:
        raise RuntimeError("Docker runtime job ID does not match the active execution lease.")
    job_id = identity.job_id if identity is not None else assessment_job_id
    values = {"com.securewise.job-id": job_id} if job_id else {}
    if identity is not None:
        values.update(
            {
                "com.securewise.worker-id": identity.worker_id,
                "com.securewise.execution-lease-id": identity.execution_lease_id,
                "com.securewise.fencing-token": identity.fencing_token,
            }
        )
    for key, value in values.items():
        labels.extend(("--label", f"{key}={value}"))
    return labels


@contextmanager
def assessment_runtime_context(
    *,
    job_type: str,
    job_id: str,
    worker_id: str,
    execution_lease_id: str,
    fencing_token: str,
) -> Iterator[None]:
    """Track every subprocess created while a fenced assessment is executing."""
    identity = AssessmentRuntimeIdentity(
        job_type=job_type,
        job_id=job_id,
        worker_id=worker_id,
        execution_lease_id=execution_lease_id,
        fencing_token=fencing_token,
    )
    from apps.securewise.services.worker import assert_execution_lease

    assert_execution_lease(worker_id, job_type, job_id, fencing_token)
    token = _runtime_identity.set(identity)
    original_popen = subprocess.Popen

    def tracked_popen(*args, **kwargs):
        return _tracked_popen(original_popen, identity, *args, **kwargs)

    subprocess.Popen = tracked_popen
    try:
        yield
    finally:
        subprocess.Popen = original_popen
        _runtime_identity.reset(token)


def _tracked_popen(original_popen, identity: AssessmentRuntimeIdentity, *args, **kwargs):
    from django.db import transaction

    from apps.securewise.models import SecureWiseAssessmentRuntime, SecureWiseExecutionLease
    from apps.securewise.services.worker import ExecutionLeaseLost

    runtime_type, runtime_name = _runtime_kind(args)
    runtime_id = uuid.uuid4()
    with transaction.atomic():
        lease = (
            SecureWiseExecutionLease.objects.select_for_update()
            .filter(
                key=identity.execution_lease_id,
                job_type=identity.job_type,
                job_id=identity.job_id,
                worker_id=identity.worker_id,
                fencing_token=identity.fencing_token,
            )
            .first()
        )
        if lease is None:
            raise ExecutionLeaseLost("The assessment lease was lost before starting a subprocess.")
        SecureWiseAssessmentRuntime.objects.create(
            id=runtime_id,
            job_type=identity.job_type,
            job_id=identity.job_id,
            worker_id=identity.worker_id,
            execution_lease_id=identity.execution_lease_id,
            fencing_token=identity.fencing_token,
            runtime_type=runtime_type,
            runtime_name=runtime_name,
            status="starting",
        )

    kwargs = dict(kwargs)
    kwargs["start_new_session"] = True
    try:
        process = original_popen(*args, **kwargs)
    except OSError:
        _update_runtime(runtime_id, identity, status="completed", completed_at=datetime.now().astimezone())
        raise
    except BaseException:
        _update_runtime(runtime_id, identity, status="unknown")
        raise

    try:
        group_id = os.getpgid(process.pid)
    except OSError:
        group_id = process.pid
    updated = _update_runtime(
        runtime_id,
        identity,
        pid=process.pid,
        process_group_id=group_id,
        process_start_ticks=_process_start_ticks(process.pid),
        status="running",
    )
    if not updated:
        _terminate_process_group(group_id)
        raise ExecutionLeaseLost("The subprocess was started but its fenced runtime record could not be updated.")

    original_wait = process.wait
    original_poll = process.poll

    def finalize(return_code):
        if return_code is None:
            return
        status = "completed"
        if runtime_type == "docker_build" and return_code in (-signal.SIGKILL, -signal.SIGTERM, 137, 143):
            status = "unknown"
        _update_runtime(
            runtime_id,
            identity,
            status=status,
            completed_at=datetime.now().astimezone() if status == "completed" else None,
        )

    def tracked_wait(*wait_args, **wait_kwargs):
        return_code = original_wait(*wait_args, **wait_kwargs)
        finalize(return_code)
        return return_code

    def tracked_poll():
        return_code = original_poll()
        finalize(return_code)
        return return_code

    process.wait = tracked_wait
    process.poll = tracked_poll
    return process


def _runtime_kind(args) -> tuple[str, str]:
    if not args:
        return "subprocess", "unknown"
    command = args[0]
    if isinstance(command, (list, tuple)) and command:
        executable = os.path.basename(str(command[0]))[:120]
        command_words = [str(part) for part in command[1:4]]
        if executable == "docker" and "build" in command_words:
            return "docker_build", executable
        if executable == "docker" and "run" in command_words:
            return "docker_container", executable
        return "subprocess", executable
    return "subprocess", os.path.basename(str(command))[:120]


def _update_runtime(runtime_id, identity: AssessmentRuntimeIdentity, **values) -> bool:
    from django.db import close_old_connections

    from apps.securewise.models import SecureWiseAssessmentRuntime

    close_old_connections()
    try:
        updated = SecureWiseAssessmentRuntime.objects.filter(
            id=runtime_id,
            job_type=identity.job_type,
            job_id=identity.job_id,
            worker_id=identity.worker_id,
            execution_lease_id=identity.execution_lease_id,
            fencing_token=identity.fencing_token,
        ).update(**values)
        return updated == 1
    except Exception:
        logger.exception("Could not update a fenced SecureWise assessment runtime record.")
        return False
    finally:
        close_old_connections()


def process_group_is_terminated(process_group_id: int) -> bool:
    if process_group_id <= 0:
        return False
    try:
        os.killpg(process_group_id, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def _terminate_process_group(process_group_id: int) -> None:
    try:
        os.killpg(process_group_id, signal.SIGKILL)
    except OSError:
        return


def _process_start_ticks(pid: int) -> int | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
        fields = stat[stat.rfind(")") + 2 :].split()
        return int(fields[19])
    except (OSError, ValueError, IndexError):
        return None
