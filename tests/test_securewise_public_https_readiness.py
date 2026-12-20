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


class PublicHTTPSRestrictedWorkerTests(SimpleTestCase):
    def test_worker_checks_membership_and_audits_without_loading_user(self):
        from apps.securewise.models import (
            SecureWiseAuditLog,
            SecureWiseMembership,
            SecureWiseScan,
            SecureWiseWorkerRegistration,
        )
        from apps.securewise.permissions import WRITE_ROLES
        from apps.securewise.services.public_website import execute_public_check

        # No triggered_by or organization object: a restricted DB role must
        # never dereference the auth_user foreign key.
        scan = SimpleNamespace(
            id="scan-id",
            status="worker_claimed",
            triggered_by_id=7,
            organization_id=9,
            project=SimpleNamespace(organization_id=9),
            target_url="https://example.com/",
        )
        for authorized in (True, False):
            with (
                self.subTest(authorized=authorized),
                patch("apps.securewise.services.public_website.valid_public_check", return_value=True),
                patch.object(SecureWiseWorkerRegistration.objects, "filter") as registration,
                patch.object(SecureWiseScan.objects, "filter") as scans,
                patch.object(SecureWiseMembership.objects, "filter") as memberships,
                patch.object(SecureWiseAuditLog.objects, "create") as audit,
                patch(
                    "apps.securewise.services.public_website.inspect_origin", return_value={"http_status": 200}
                ) as inspect,
            ):
                registration.return_value.exists.return_value = True
                scans.return_value.update.return_value = 1
                memberships.return_value.exists.return_value = authorized

                execute_public_check(scan, "website-worker")

                memberships.assert_called_once_with(organization_id=9, user_id=7, role__in=WRITE_ROLES)
                if authorized:
                    inspect.assert_called_once_with(scan.target_url, worker_id="website-worker")
                else:
                    inspect.assert_not_called()
                assert scans.return_value.update.call_args.kwargs["status"] == (
                    "completed_partial" if authorized else "failed"
                )
                assert audit.call_args.kwargs["user_id"] == 7
                assert audit.call_args.kwargs["organization_id"] == 9
