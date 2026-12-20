from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from apps.securewise.services.public_website import public_https_readiness


class PublicHTTPSReadinessTests(SimpleTestCase):
    @staticmethod
    def registration(profile, capabilities):
        return SimpleNamespace(metrics={"worker_profile": profile}, capabilities=capabilities)

    def test_older_workers_do_not_mask_capable_website_worker(self):
        workers = [
            self.registration("lightweight", ["sast", "sca"]),
            self.registration("website_passive", ["dast", "url_egress_restricted"]),
            self.registration("website_passive", ["dast", "url_egress_restricted", "public_https_metadata"]),
        ]
        with patch.dict("os.environ", {"SECUREWISE_PUBLIC_HTTPS_CHECKS_ENABLED": "true"}):
            result = public_https_readiness(workers)
        assert result == {"feature_enabled": True, "worker_ready": True, "ready": True, "blockers": []}

    def test_split_capabilities_never_make_a_worker_ready(self):
        workers = [
            self.registration("website_passive", ["dast", "url_egress_restricted"]),
            self.registration("standard", ["public_https_metadata"]),
        ]
        with patch.dict("os.environ", {"SECUREWISE_PUBLIC_HTTPS_CHECKS_ENABLED": "true"}):
            result = public_https_readiness(workers)
        assert not result["ready"]
        assert not result["worker_ready"]
        assert result["blockers"][0]["code"] == "no_public_https_worker"

    def test_disabled_feature_and_missing_worker_are_distinct(self):
        with patch.dict("os.environ", {"SECUREWISE_PUBLIC_HTTPS_CHECKS_ENABLED": "false"}):
            result = public_https_readiness([])
        assert not result["ready"]
        assert {blocker["code"] for blocker in result["blockers"]} == {"feature_disabled", "no_public_https_worker"}
