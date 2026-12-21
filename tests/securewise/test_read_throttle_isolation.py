from types import SimpleNamespace
from uuid import uuid4

from django.core.cache.backends.locmem import LocMemCache

import pytest

from guidewisey.throttles import GuideWiseyUserRateThrottle, SecureWiseReadRateThrottle


@pytest.fixture
def allow_request(monkeypatch):
    cache = LocMemCache(f"quota-test-{uuid4()}", {})
    rates = {"user": "1/day", "securewise_read": "2/day"}
    for throttle in (GuideWiseyUserRateThrottle, SecureWiseReadRateThrottle):
        monkeypatch.setattr(throttle, "cache", cache)
        monkeypatch.setattr(throttle, "THROTTLE_RATES", rates)

    def allow(path, method="GET", user_id=42, authenticated=True):
        request = SimpleNamespace(
            path_info=path,
            method=method,
            user=SimpleNamespace(pk=user_id, is_authenticated=authenticated),
            META={"REMOTE_ADDR": "192.0.2.1"},
        )
        return all(
            throttle().allow_request(request, None)
            for throttle in (GuideWiseyUserRateThrottle, SecureWiseReadRateThrottle)
        )

    return allow


def test_securewise_read_quota_does_not_consume_other_tools_quota(allow_request):
    assert allow_request("/api/securewise/scans/id/progress/")
    assert allow_request("/api/securewise/projects/")
    assert not allow_request("/api/securewise/scans/worker-status/")
    assert allow_request("/api/accounts/me/")
    assert not allow_request("/api/accounts/me/")


def test_other_tools_quota_does_not_consume_securewise_read_quota(allow_request):
    assert allow_request("/api/accounts/me/")
    assert not allow_request("/api/accounts/me/")
    assert allow_request("/api/securewise/scans/id/progress/")
    assert allow_request("/api/securewise/projects/", method="HEAD")
    assert not allow_request("/api/securewise/scans/worker-status/")


def test_mutations_and_similar_paths_keep_existing_user_quota(allow_request):
    assert allow_request("/api/securewise/scans/", method="POST")
    assert not allow_request("/api/securewise/scans/id/cancel/", method="POST")
    assert not allow_request("/api/securewise-other/projects/")
    assert not allow_request("/api/accounts/me/")
    assert allow_request("/api/securewise/scans/")


def test_unauthenticated_requests_never_get_authenticated_read_bucket(allow_request):
    assert allow_request("/api/securewise/projects/", authenticated=False)
    assert not allow_request("/api/securewise/scans/", authenticated=False)


def test_read_quota_is_per_user(allow_request):
    assert allow_request("/api/securewise/scans/", user_id=1)
    assert allow_request("/api/securewise/scans/", user_id=1)
    assert not allow_request("/api/securewise/scans/", user_id=1)
    assert allow_request("/api/securewise/scans/", user_id=2)
