from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.db import close_old_connections, connection
from django.utils import timezone

import pytest
from rest_framework.test import APIClient

from apps.securewise.models import (
    SecureWiseAssessmentIdempotency,
    SecureWiseMembership,
    SecureWiseOrganization,
    SecureWiseProject,
    SecureWiseRepository,
    SecureWiseScan,
    SecureWiseWorkerLifecycle,
    SecureWiseWorkerRegistration,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def assessment_context(django_user_model):
    user = django_user_model.objects.create_user(username="idempotent-owner")
    organization = SecureWiseOrganization.objects.create(name="Idempotent", slug="idempotent", owner=user)
    SecureWiseMembership.objects.create(organization=organization, user=user, role="owner")
    project = SecureWiseProject.objects.create(
        name="Idempotent", slug="idempotent", organization=organization, created_by=user
    )
    repository = SecureWiseRepository.objects.create(
        organization=organization,
        project=project,
        name="fixture",
        repository_url="https://github.com/example/fixture",
        clone_url="https://github.com/example/fixture.git",
        access_mode="public",
        created_by=user,
    )
    client = APIClient()
    client.force_authenticate(user=user)
    return client, user, organization, project, repository


def test_repeated_create_returns_same_scan_without_storing_request(assessment_context):
    client, _, _, project, repository = assessment_context
    payload = {"project": str(project.id), "repository": str(repository.id), "scan_type": "sast"}
    headers = {"HTTP_IDEMPOTENCY_KEY": "assessment-key-123456"}
    first = client.post("/api/securewise/scans/", payload, format="json", **headers)
    second = client.post("/api/securewise/scans/", payload, format="json", **headers)
    assert first.status_code == second.status_code == 201
    assert first.data["id"] == second.data["id"]
    assert SecureWiseScan.objects.count() == 1
    record = SecureWiseAssessmentIdempotency.objects.get()
    assert headers["HTTP_IDEMPOTENCY_KEY"] not in record.key_digest
    assert str(project.id) not in record.request_digest


def test_same_key_with_changed_request_is_rejected(assessment_context):
    client, _, _, project, repository = assessment_context
    payload = {"project": str(project.id), "repository": str(repository.id), "scan_type": "sast"}
    headers = {"HTTP_IDEMPOTENCY_KEY": "assessment-key-123456"}
    assert client.post("/api/securewise/scans/", payload, format="json", **headers).status_code == 201
    payload["scan_type"] = "sca"
    assert client.post("/api/securewise/scans/", payload, format="json", **headers).status_code == 409
    assert SecureWiseScan.objects.count() == 1


def test_user_bound_retry_key_cannot_be_replayed_by_another_user(assessment_context, django_user_model):
    client, user, organization, project, repository = assessment_context
    other = django_user_model.objects.create_user(username="idempotent-session-change")
    SecureWiseMembership.objects.create(organization=organization, user=other, role="security_engineer")
    payload = {"project": str(project.id), "repository": str(repository.id), "scan_type": "sast"}
    headers = {"HTTP_IDEMPOTENCY_KEY": f"u{user.pk}.assessment-key-123456"}
    assert client.post("/api/securewise/scans/", payload, format="json", **headers).status_code == 201
    client.force_authenticate(user=other)
    assert client.post("/api/securewise/scans/", payload, format="json", **headers).status_code == 403
    assert SecureWiseScan.objects.count() == 1


def test_idempotency_is_user_scoped_and_replay_respects_tenant_access(assessment_context, django_user_model):
    client, user, organization, project, repository = assessment_context
    payload = {"project": str(project.id), "repository": str(repository.id), "scan_type": "sast"}
    headers = {"HTTP_IDEMPOTENCY_KEY": "assessment-key-123456"}
    assert client.post("/api/securewise/scans/", payload, format="json", **headers).status_code == 201
    other = django_user_model.objects.create_user(username="idempotent-other")
    SecureWiseMembership.objects.create(organization=organization, user=other, role="security_engineer")
    other_client = APIClient()
    other_client.force_authenticate(user=other)
    assert other_client.post("/api/securewise/scans/", payload, format="json", **headers).status_code == 201
    assert SecureWiseScan.objects.count() == 2
    SecureWiseMembership.objects.filter(organization=organization, user=user).update(role="viewer")
    assert client.post("/api/securewise/scans/", payload, format="json", **headers).status_code == 403
    SecureWiseMembership.objects.filter(organization=organization, user=user).delete()
    assert client.post("/api/securewise/scans/", payload, format="json", **headers).status_code == 409


def test_termination_rejects_submission_with_retry_after_without_consuming_key(assessment_context):
    client, user, organization, project, repository = assessment_context
    scan = SecureWiseScan.objects.create(
        organization=organization,
        project=project,
        repository=repository,
        scan_type="sast",
        status="pending",
        triggered_by=user,
    )
    SecureWiseWorkerRegistration.objects.create(
        worker_id="idempotent-worker",
        capabilities=["sast"],
        metrics={"architecture": "amd64"},
        status="online",
        last_seen_at=timezone.now(),
    )
    lifecycle = SecureWiseWorkerLifecycle.objects.create(key="global", state="terminating")
    url = f"/api/securewise/scans/{scan.id}/start/"
    headers = {"HTTP_IDEMPOTENCY_KEY": "assessment-key-123456"}
    blocked = client.post(url, {}, format="json", **headers)
    assert blocked.status_code == 503
    assert blocked["Retry-After"] == "30"
    assert not SecureWiseAssessmentIdempotency.objects.exists()
    lifecycle.state = "running"
    lifecycle.save(update_fields=("state",))
    accepted = client.post(url, {}, format="json", **headers)
    repeated = client.post(url, {}, format="json", **headers)
    assert accepted.status_code == repeated.status_code == 200
    assert accepted.data["id"] == repeated.data["id"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="Requires PostgreSQL transaction locking")
def test_concurrent_submissions_with_same_key_create_one_scan(assessment_context):
    _, user, _, project, repository = assessment_context
    payload = {"project": str(project.id), "repository": str(repository.id), "scan_type": "sast"}
    barrier = Barrier(2, timeout=10)

    def submit():
        close_old_connections()
        try:
            client = APIClient()
            client.force_authenticate(user=user)
            barrier.wait()
            response = client.post(
                "/api/securewise/scans/",
                payload,
                format="json",
                HTTP_IDEMPOTENCY_KEY="assessment-concurrent-key-123456",
            )
            return response.status_code, response.data["id"]
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: submit(), range(2)))
    assert results[0] == results[1]
    assert results[0][0] == 201
    assert SecureWiseScan.objects.count() == 1
    assert SecureWiseAssessmentIdempotency.objects.count() == 1
