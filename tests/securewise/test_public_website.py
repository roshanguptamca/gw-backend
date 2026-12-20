from types import SimpleNamespace
from unittest.mock import Mock

from django.db import connection
from django.urls import reverse

import pytest
from rest_framework.test import APIClient

from apps.securewise.models import (
    SecureWiseMembership,
    SecureWiseOrganization,
    SecureWiseProject,
    SecureWiseScan,
)
from apps.securewise.services import public_website, runners, worker
from apps.securewise.services.url_security import URLSecurityError

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "value",
    [
        "http://example.com/",
        "https://example.com:8443/",
        "https://example.com/a",
        "https://example.com/?token=x",
        "https://example.com/#fragment",
        "https://user:pass@example.com/",
        "https://127.0.0.1/",
        "https://[::1]/",
        "https://metadata.google.internal/",
        "https://localhost/",
        "https://example.com/%2f",
        "https://example.com/\n",
    ],
)
def test_rejects_non_origin_or_credential_bearing_inputs(value):
    with pytest.raises(URLSecurityError):
        public_website.canonical_url(value)


def test_canonical_public_origin():
    assert public_website.canonical_url("https://EXAMPLE.COM:443") == "https://example.com/"


@pytest.fixture
def project(django_user_model):
    user = django_user_model.objects.create_user(username="public-check-owner")
    org = SecureWiseOrganization.objects.create(name="Public", slug="public-checks", owner=user)
    SecureWiseMembership.objects.create(organization=org, user=user, role="owner")
    return SecureWiseProject.objects.create(organization=org, name="P", slug="p", created_by=user)


@pytest.fixture
def registration(monkeypatch):
    monkeypatch.setenv("SECUREWISE_PUBLIC_HTTPS_CHECKS_ENABLED", "true")
    monkeypatch.setenv("SECUREWISE_WORKER_PROFILE", "website_passive")
    monkeypatch.setattr("apps.securewise.services.url_security.url_egress_enforced", lambda: True)
    monkeypatch.setattr(worker, "worker_resource_metrics", lambda: {})
    monkeypatch.setattr(runners, "_available_worker_memory_bytes", lambda: 400 * 1024 * 1024)
    return worker.register_worker("public-web-test")


def test_capability_is_opt_in(monkeypatch, registration):
    assert public_website.CAPABILITY in registration.capabilities
    monkeypatch.delenv("SECUREWISE_PUBLIC_HTTPS_CHECKS_ENABLED", raising=False)
    assert public_website.CAPABILITY not in worker.register_worker("public-web-test").capabilities


def _check(project, **extra):
    return SecureWiseScan.objects.create(
        project=project,
        organization=project.organization,
        triggered_by=project.created_by,
        scan_type="dast",
        target_url="https://example.com/",
        status="queued",
        scanner_metadata={public_website.MARKER: True},
        **extra,
    )


def test_dedicated_worker_claims_public_check_only_when_opted_in(project, registration, monkeypatch):
    scan = _check(project)
    monkeypatch.delenv("SECUREWISE_PUBLIC_HTTPS_CHECKS_ENABLED", raising=False)
    assert worker.claim_next_job(registration.worker_id) is None
    monkeypatch.setenv("SECUREWISE_PUBLIC_HTTPS_CHECKS_ENABLED", "true")
    assert worker.claim_next_job(registration.worker_id) == ("scan", str(scan.id))


def test_private_dns_never_connects(registration, monkeypatch):
    monkeypatch.setattr(public_website, "resolve_public_addresses", lambda host: ("127.0.0.1",))
    socket_connect = Mock()
    monkeypatch.setattr(public_website.socket, "create_connection", socket_connect)
    with pytest.raises(URLSecurityError):
        public_website.inspect_origin("https://example.com/", worker_id=registration.worker_id)
    socket_connect.assert_not_called()


def test_single_head_no_redirect_or_header_values(registration, monkeypatch):
    monkeypatch.setattr(public_website, "resolve_public_addresses", lambda host: ("93.184.216.34",))
    response = SimpleNamespace(
        status=302,
        getheaders=lambda: [
            ("Location", "https://other.example.com/"),
            ("Set-Cookie", "secret-value"),
            ("Strict-Transport-Security", "max-age=300"),
        ],
    )
    calls = []

    class FakeConnection:
        def __init__(self, *args, **kwargs):
            self.sock = None

        def request(self, method, path, headers):
            calls.append((method, path, headers))

        def getresponse(self):
            return response

        def close(self):
            pass

    monkeypatch.setattr(public_website.http.client, "HTTPSConnection", FakeConnection)
    result = public_website.inspect_origin("https://example.com/", worker_id=registration.worker_id)
    assert calls == [("HEAD", "/", {"Host": "example.com", "Connection": "close"})]
    assert result["http_status"] == 302
    assert result["headers_present"]["strict-transport-security"] is True
    assert result["redirect_followed"] is False
    assert "secret-value" not in str(result) and "other.example.com" not in str(result)


def test_public_result_does_not_create_findings(project, registration, monkeypatch):
    scan = _check(project)
    assert worker.claim_next_job(registration.worker_id) == ("scan", str(scan.id))
    scan.refresh_from_db()
    monkeypatch.setattr(public_website, "inspect_origin", lambda *args, **kwargs: {"http_status": 200})
    public_website.execute_public_check(scan, registration.worker_id)
    scan.refresh_from_db()
    assert scan.status == "completed_partial"
    assert scan.quality_gate_passed is None
    assert scan.scanner_metadata["public_https_result"] == {"http_status": 200}
    assert not scan.engine_results.exists()


def test_api_accepts_public_check_without_ownership_but_not_credentials(project, registration):
    if connection.vendor != "postgresql":
        pytest.skip("Public checks deliberately require PostgreSQL quota locking")
    client = APIClient()
    client.force_authenticate(project.created_by)
    url = reverse("sw-scans-public-https-check")
    payload = {"project": str(project.id), "url": "https://example.com/"}
    assert client.post(url, {**payload, "credentials": {"token": "test"}}, format="json").status_code == 400
    result = client.post(url, payload, format="json")
    assert result.status_code == 201
    scan = SecureWiseScan.objects.get(id=result.data["id"])
    assert scan.testing_authorization_id is None and scan.repository_id is None
    assert client.post(url, payload, format="json").status_code == 429
    assert client.post(reverse("sw-scans-start", args=[scan.id]), {}, format="json").status_code == 400
