"""Read-only preflight regressions; no live daemon, cloud or database required."""

import hashlib
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from scripts import check_securewise_mvp_host as preflight


class TestMvpHostPreflight(TestCase):
    def test_missing_socket_never_falls_back_to_rootful_daemon(self):
        with patch.object(preflight, "command") as command:
            for path in (None, Path("/var/run/docker.sock"), Path("/run/user/0/docker.sock")):
                assert preflight.rootless_endpoint(path) is None
            command.assert_not_called()

    def test_rootless_daemon_must_explicitly_identify_itself(self):
        path = Path("/run/user/10001/docker.sock")
        info = type("Info", (), {"st_mode": 0o140600, "st_uid": 10001})()
        with (
            patch.object(Path, "lstat", return_value=info),
            patch.object(Path, "resolve", return_value=path),
            patch.object(preflight, "command", return_value='["name=seccomp"]'),
        ):
            assert preflight.rootless_endpoint(path) is None
        with (
            patch.object(Path, "lstat", return_value=info),
            patch.object(Path, "resolve", return_value=path),
            patch.object(preflight, "command", return_value='["name=rootless"]'),
        ):
            assert preflight.rootless_endpoint(path) == "unix:///run/user/10001/docker.sock"

    def test_stale_or_changed_egress_proof_fails_closed(self):
        rules = "test fixture rules\n"
        proof = {
            "verified": True,
            "hostname": "fixture",
            "checked_at": 1000,
            "ruleset_sha256": hashlib.sha256(rules.rstrip("\n").encode()).hexdigest(),
        }
        with (
            patch.object(preflight, "root_owned_file", return_value=True),
            patch.object(Path, "read_text", return_value=json.dumps(proof)),
            patch.object(preflight.socket, "gethostname", return_value="fixture"),
            patch.object(preflight, "command", return_value=rules),
        ):
            assert preflight.egress_proof_matches(Path("/fixture"), 1100)
            assert not preflight.egress_proof_matches(Path("/fixture"), 1301)
            assert not preflight.egress_proof_matches(Path("/fixture"), 999)
        with (
            patch.object(preflight, "root_owned_file", return_value=True),
            patch.object(Path, "read_text", return_value=json.dumps(proof)),
            patch.object(preflight.socket, "gethostname", return_value="fixture"),
            patch.object(preflight, "command", return_value="changed rules"),
        ):
            assert not preflight.egress_proof_matches(Path("/fixture"), 1100)

    def test_poweroff_deadline_is_bounded(self):
        path = Path("/fixture")
        with (
            patch.object(preflight, "root_owned_file", return_value=True),
            patch.object(Path, "read_text", return_value="MODE=poweroff\nUSEC=2000000000"),
        ):
            assert preflight.shutdown_observed(path, 1000)
            assert not preflight.shutdown_observed(path, 2001)
            assert not preflight.shutdown_observed(path, -2000)

    def test_report_does_not_claim_ready_or_execute_jobs(self):
        with (
            patch.object(preflight, "service_active", return_value=True),
            patch.object(preflight, "shutdown_observed", return_value=True),
            patch.object(preflight, "egress_proof_matches", return_value=True),
            patch.object(preflight, "rootless_endpoint", return_value="unix:///run/user/10001/docker.sock"),
            patch.object(preflight, "command", return_value="fixture-image") as command,
        ):
            report = preflight.collect(Path("/run/user/10001/docker.sock"))
        assert all(report["observed"].values())
        assert not report["assessment_execution_verified"]
        assert not report["database_isolation_verified"]
        assert not report["credential_parity_verified"]
        assert not report["aws_cost_limit_verified"]
        assert report["readiness_decision"] == "not_evaluated"
        assert command.call_count == 2
        for call in command.call_args_list:
            assert call.args[:5] == ("docker", "--host", "unix:///run/user/10001/docker.sock", "image", "inspect")
