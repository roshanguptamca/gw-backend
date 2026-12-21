from pathlib import Path

import pytest

from apps.securewise.runtime import worker_images


def test_playwright_image_build_context_contains_only_pinned_runtime_sources(monkeypatch, tmp_path):
    dockerfile = tmp_path / "Dockerfile.securewise-playwright"
    dockerfile.write_text("FROM pinned-image\n")
    runner_source = tmp_path / "apps/securewise/browser/runner.cjs"
    runner_source.parent.mkdir(parents=True)
    runner_source.write_text("console.log('test runner')\n")
    (tmp_path / ".env").write_text("PRIVATE_VALUE=not-in-build-context\n")
    image_available = {"playwright": False}
    build_context_files = []

    monkeypatch.setattr(worker_images, "is_docker_available", lambda: (True, ""))
    monkeypatch.setattr(worker_images, "is_docker_rootless", lambda: True)
    monkeypatch.setattr(worker_images, "is_autopentest_api_worker", lambda: False)
    monkeypatch.setattr(worker_images, "autopentest_api_worker_configured", lambda: False)
    monkeypatch.setattr(worker_images, "browser_worker_configured", lambda: True)
    monkeypatch.setattr(
        worker_images,
        "is_docker_image_available",
        lambda image: image_available["playwright"] if image == worker_images.PLAYWRIGHT_RUNNER_IMAGE else False,
    )

    def build(command, *, cwd=None):
        assert command[:3] == ["docker", "build", "--pull"]
        assert command[command.index("--memory") + 1] == "2g"
        assert command[command.index("--cpus") + 1] == "2.0"
        build_context_files.extend(path.relative_to(cwd).as_posix() for path in Path(cwd).rglob("*") if path.is_file())
        image_available["playwright"] = True

    monkeypatch.setattr(worker_images, "_run_docker", build)

    status = worker_images.prepare_worker_runtime_images(tmp_path)

    assert set(build_context_files) == {
        "Dockerfile.securewise-playwright",
        "apps/securewise/browser/runner.cjs",
    }
    assert status["playwright"] is True


def test_api_runner_image_is_pulled_only_for_configured_rootless_api_worker(monkeypatch, tmp_path):
    image_available = {"api": False}
    commands = []

    monkeypatch.setattr(worker_images, "is_docker_available", lambda: (True, ""))
    monkeypatch.setattr(worker_images, "is_docker_rootless", lambda: True)
    monkeypatch.setattr(worker_images, "is_autopentest_api_worker", lambda: True)
    monkeypatch.setattr(worker_images, "autopentest_api_worker_configured", lambda: True)
    monkeypatch.setattr(worker_images, "browser_worker_configured", lambda: False)
    monkeypatch.setattr(
        worker_images,
        "is_docker_image_available",
        lambda image: image_available["api"] if image == worker_images.API_REQUEST_RUNNER_IMAGE else False,
    )

    def pull(command, *, cwd=None):
        commands.append(command)
        image_available["api"] = True

    monkeypatch.setattr(worker_images, "_run_docker", pull)

    status = worker_images.prepare_worker_runtime_images(tmp_path)

    assert commands == [["docker", "pull", worker_images.API_REQUEST_RUNNER_IMAGE]]
    assert status["api_request_runner"] is True


def test_configured_runtime_fails_closed_without_rootless_docker(monkeypatch, tmp_path):
    monkeypatch.setattr(worker_images, "is_docker_available", lambda: (True, ""))
    monkeypatch.setattr(worker_images, "is_docker_rootless", lambda: False)
    monkeypatch.setattr(worker_images, "is_autopentest_api_worker", lambda: False)
    monkeypatch.setattr(worker_images, "autopentest_api_worker_configured", lambda: False)
    monkeypatch.setattr(worker_images, "browser_worker_configured", lambda: True)

    with pytest.raises(worker_images.RuntimeImagePreparationError, match="rootless Docker"):
        worker_images.prepare_worker_runtime_images(tmp_path)
