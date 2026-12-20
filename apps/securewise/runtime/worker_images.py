"""Prepare only the pinned runtime images explicitly enabled for a worker."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from apps.securewise.runtime.docker_runner import (
    API_REQUEST_RUNNER_IMAGE,
    is_docker_available,
    is_docker_image_available,
    is_docker_rootless,
)
from apps.securewise.services.worker_profile import (
    autopentest_api_worker_configured,
    browser_worker_configured,
    is_autopentest_api_worker,
)

PLAYWRIGHT_RUNNER_IMAGE = "securewise-playwright:1.57.0"
_PLAYWRIGHT_DOCKERFILE = "Dockerfile.securewise-playwright"
_PLAYWRIGHT_RUNNER_SOURCE = Path("apps/securewise/browser/runner.cjs")


class RuntimeImagePreparationError(RuntimeError):
    """Raised when an explicitly enabled worker runtime cannot be prepared safely."""


def runtime_image_status() -> dict[str, bool]:
    docker_available = is_docker_available()[0]
    return {
        "docker_available": docker_available,
        "docker_rootless": bool(docker_available and is_docker_rootless()),
        "api_request_runner": bool(docker_available and is_docker_image_available(API_REQUEST_RUNNER_IMAGE)),
        "playwright": bool(docker_available and is_docker_image_available(PLAYWRIGHT_RUNNER_IMAGE)),
    }


def _run_docker(command: list[str], *, cwd: Path | None = None) -> None:
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeImagePreparationError("The configured Docker runtime could not be prepared.") from exc
    if result.returncode != 0:
        raise RuntimeImagePreparationError("The configured Docker runtime could not be prepared.")


def _require_rootless_docker() -> None:
    if not is_docker_available()[0] or not is_docker_rootless():
        raise RuntimeImagePreparationError("Configured SecureWise runtime images require rootless Docker.")


def _prepare_playwright_image(repository_root: Path) -> None:
    dockerfile = repository_root / _PLAYWRIGHT_DOCKERFILE
    runner_source = repository_root / _PLAYWRIGHT_RUNNER_SOURCE
    if not dockerfile.is_file() or not runner_source.is_file():
        raise RuntimeImagePreparationError("The pinned Playwright runtime sources are missing.")

    # Keep unrelated repository files, including local configuration, out of the Docker build context.
    with tempfile.TemporaryDirectory(prefix="securewise-playwright-") as directory:
        context = Path(directory)
        shutil.copyfile(dockerfile, context / _PLAYWRIGHT_DOCKERFILE)
        destination = context / _PLAYWRIGHT_RUNNER_SOURCE
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(runner_source, destination)
        _run_docker(
            [
                "docker",
                "build",
                "--pull",
                "--memory",
                "2g",
                "--cpus",
                "2.0",
                "--tag",
                PLAYWRIGHT_RUNNER_IMAGE,
                "--file",
                _PLAYWRIGHT_DOCKERFILE,
                ".",
            ],
            cwd=context,
        )


def prepare_worker_runtime_images(repository_root: Path) -> dict[str, bool]:
    """Pull/build explicitly configured images and return verified local image availability."""
    docker_available = is_docker_available()[0]
    if is_autopentest_api_worker() and autopentest_api_worker_configured():
        _require_rootless_docker()
        if not is_docker_image_available(API_REQUEST_RUNNER_IMAGE):
            _run_docker(["docker", "pull", API_REQUEST_RUNNER_IMAGE])
        if not is_docker_image_available(API_REQUEST_RUNNER_IMAGE):
            raise RuntimeImagePreparationError("The API request-runner image is unavailable after preparation.")

    if browser_worker_configured() and not is_autopentest_api_worker():
        _require_rootless_docker()
        if not is_docker_image_available(PLAYWRIGHT_RUNNER_IMAGE):
            _prepare_playwright_image(repository_root)
        if not is_docker_image_available(PLAYWRIGHT_RUNNER_IMAGE):
            raise RuntimeImagePreparationError("The pinned Playwright image is unavailable after preparation.")

    return (
        runtime_image_status()
        if docker_available
        else {
            "docker_available": False,
            "docker_rootless": False,
            "api_request_runner": False,
            "playwright": False,
        }
    )
