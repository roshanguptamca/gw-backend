from types import SimpleNamespace

import pytest
import requests

from apps.securewise.services import worker_provisioning


@pytest.fixture
def configured_app(monkeypatch):
    monkeypatch.setenv("SECUREWISE_PROVISIONER_GITHUB_APP_ID", "123")
    monkeypatch.setenv("SECUREWISE_PROVISIONER_GITHUB_INSTALLATION_ID", "456")
    monkeypatch.setenv("SECUREWISE_PROVISIONER_GITHUB_PRIVATE_KEY", "synthetic-private-key")
    monkeypatch.setattr(worker_provisioning, "_app_token", lambda app_id, key: "synthetic-app-token")


def test_dispatch_scopes_token_and_workflow_to_production(configured_app, monkeypatch):
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        if len(calls) == 1:
            return SimpleNamespace(status_code=201, json=lambda: {"token": "synthetic-installation-token"})
        return SimpleNamespace(status_code=204)

    monkeypatch.setattr(worker_provisioning.requests, "post", post)
    assert worker_provisioning.dispatch_worker_deployment() is None
    assert calls[0][0] == "https://api.github.com/app/installations/456/access_tokens"
    assert calls[0][1]["json"] == {
        "repositories": ["gw-backend"],
        "permissions": {"actions": "write", "metadata": "read"},
    }
    assert calls[1][0].endswith(
        "/repos/roshanguptamca/gw-backend/actions/workflows/securewise-worker-deployment.yml/dispatches"
    )
    assert calls[1][1]["json"] == {"ref": "main"}
    assert all(call[1]["allow_redirects"] is False for call in calls)
    assert all(call[1]["timeout"] == (5, 15) for call in calls)


@pytest.mark.parametrize(
    "failure", [requests.Timeout("synthetic-secret"), requests.ConnectionError("synthetic-secret")]
)
def test_ambiguous_dispatch_failure_is_not_retried_or_exposed(configured_app, monkeypatch, failure):
    calls = []

    def post(url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            return SimpleNamespace(status_code=201, json=lambda: {"token": "synthetic-installation-token"})
        raise failure

    monkeypatch.setattr(worker_provisioning.requests, "post", post)
    with pytest.raises(worker_provisioning.WorkerProvisioningUncertain) as exc:
        worker_provisioning.dispatch_worker_deployment()
    assert "synthetic-secret" not in str(exc.value)
    assert len(calls) == 2


@pytest.mark.parametrize(
    ("status_code", "exception"),
    [(403, worker_provisioning.WorkerProvisioningError), (500, worker_provisioning.WorkerProvisioningUncertain)],
)
def test_dispatch_classifies_rejection_and_uncertain_server_failure(
    configured_app, monkeypatch, status_code, exception
):
    responses = iter(
        [
            SimpleNamespace(status_code=201, json=lambda: {"token": "synthetic-installation-token"}),
            SimpleNamespace(status_code=status_code),
        ]
    )
    monkeypatch.setattr(worker_provisioning.requests, "post", lambda *args, **kwargs: next(responses))
    with pytest.raises(exception):
        worker_provisioning.dispatch_worker_deployment()


def test_app_configuration_fails_closed_without_valid_identifiers(monkeypatch):
    monkeypatch.setenv("SECUREWISE_PROVISIONER_GITHUB_APP_ID", "../123")
    monkeypatch.setenv("SECUREWISE_PROVISIONER_GITHUB_INSTALLATION_ID", "456")
    monkeypatch.setenv("SECUREWISE_PROVISIONER_GITHUB_PRIVATE_KEY", "synthetic-private-key")
    with pytest.raises(worker_provisioning.WorkerProvisioningError, match="not configured"):
        worker_provisioning.dispatch_worker_deployment()


def test_rate_limited_dispatch_retries_are_bounded(configured_app, monkeypatch):
    calls = []
    sleeps = []

    def post(url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            return SimpleNamespace(status_code=201, json=lambda: {"token": "synthetic-installation-token"})
        return SimpleNamespace(status_code=429)

    monkeypatch.setattr(worker_provisioning.requests, "post", post)
    monkeypatch.setattr(worker_provisioning.time, "sleep", sleeps.append)
    with pytest.raises(worker_provisioning.WorkerProvisioningError, match="429"):
        worker_provisioning.dispatch_worker_deployment()
    assert len(calls) == 4
    assert sleeps == [1, 2]


def test_installation_token_request_retries_without_exposing_credentials(configured_app, monkeypatch):
    calls = []
    sleeps = []

    def post(url, **kwargs):
        calls.append(url)
        raise requests.ConnectionError("synthetic-secret")

    monkeypatch.setattr(worker_provisioning.requests, "post", post)
    monkeypatch.setattr(worker_provisioning.time, "sleep", sleeps.append)
    with pytest.raises(worker_provisioning.WorkerProvisioningError) as exc:
        worker_provisioning.dispatch_worker_deployment()
    assert "synthetic-secret" not in str(exc.value)
    assert len(calls) == 3
    assert sleeps == [1, 2]


@pytest.mark.parametrize(("retry_after", "expected_sleeps"), [("5", [5, 5]), ("60", [])])
def test_dispatch_respects_bounded_retry_after(configured_app, monkeypatch, retry_after, expected_sleeps):
    calls = []
    sleeps = []

    def post(url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            return SimpleNamespace(status_code=201, json=lambda: {"token": "synthetic-installation-token"})
        return SimpleNamespace(status_code=429, headers={"Retry-After": retry_after})

    monkeypatch.setattr(worker_provisioning.requests, "post", post)
    monkeypatch.setattr(worker_provisioning.time, "sleep", sleeps.append)
    with pytest.raises(worker_provisioning.WorkerProvisioningError, match="429"):
        worker_provisioning.dispatch_worker_deployment()
    assert sleeps == expected_sleeps
