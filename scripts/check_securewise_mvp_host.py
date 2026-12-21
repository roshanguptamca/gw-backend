"""Read-only host inventory for a cost-limited SecureWise MVP session."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import socket
import stat
import subprocess
import time
from pathlib import Path

PROOF = Path("/etc/securewise/url-egress-verification.json")
SHUTDOWN = Path("/run/systemd/shutdown/scheduled")
IMAGES = ("python:3.11-slim", "securewise-playwright:1.57.0")


def command(*args: str) -> str | None:
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=8, check=False)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def service_active(unit: str) -> bool:
    return command("systemctl", "is-active", "--quiet", unit) is not None


def root_owned_file(path: Path) -> bool:
    try:
        info = path.lstat()
        return stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
    except OSError:
        return False


def shutdown_observed(path: Path, now: float) -> bool:
    """Observe a local poweroff deadline, not AWS termination or billing."""
    try:
        if not root_owned_file(path):
            return False
        fields = dict(line.split("=", 1) for line in path.read_text().splitlines() if "=" in line)
        return fields.get("MODE") == "poweroff" and 0 < int(fields["USEC"]) / 1_000_000 - now <= 3600
    except (OSError, KeyError, ValueError):
        return False


def egress_proof_matches(path: Path, now: float) -> bool:
    """Check existing proof against current rules; never generate or repair proof."""
    try:
        if not root_owned_file(path):
            return False
        proof = json.loads(path.read_text())
        if not isinstance(proof, dict):
            return False
        checked_at = proof.get("checked_at")
        if not isinstance(checked_at, int) or isinstance(checked_at, bool) or not 0 <= now - checked_at <= 300:
            return False
        if proof.get("verified") is not True or proof.get("hostname") != socket.gethostname():
            return False
        rules = command("nft", "list", "ruleset")
        if not rules:
            return False
        # The existing verify.sh hashes shell command substitution (no trailing newlines).
        digest = hashlib.sha256(rules.rstrip("\n").encode()).hexdigest()
        return digest == proof.get("ruleset_sha256")
    except (OSError, ValueError):
        return False


def rootless_endpoint(path: Path | None) -> str | None:
    """Refuse remote, root-owned, symlinked and default rootful Docker sockets."""
    if path is None:
        return None
    match = re.fullmatch(r"/run/user/([1-9][0-9]*)/docker\.sock", str(path))
    if match is None:
        return None
    try:
        info = path.lstat()
        if path.resolve(strict=True) != path or not stat.S_ISSOCK(info.st_mode):
            return None
        if info.st_uid != int(match.group(1)):
            return None
        endpoint = "unix://" + str(path)
        options = json.loads(
            command("docker", "--host", endpoint, "info", "--format", "{{json .SecurityOptions}}") or "null"
        )
        return endpoint if isinstance(options, list) and "name=rootless" in options else None
    except (OSError, ValueError, RuntimeError):
        return None


def collect(rootless_socket: Path | None) -> dict:
    now = time.time()
    endpoint = rootless_endpoint(rootless_socket)
    observed = {
        "local_poweroff_within_one_hour": shutdown_observed(SHUTDOWN, now),
        "website_service_active": service_active("securewise-website-worker.service"),
        "website_egress_service_active": service_active("securewise-website-egress.service"),
        "website_egress_proof_matches": egress_proof_matches(PROOF, now),
        "rootless_docker_confirmed": endpoint is not None,
        "api_base_image_present": False,
        "playwright_image_present": False,
    }
    if endpoint is not None:
        for key, image in zip(("api_base_image_present", "playwright_image_present"), IMAGES):
            observed[key] = (
                command("docker", "--host", endpoint, "image", "inspect", "--format", "{{.Id}}", image) is not None
            )
    return {
        "mode": "read_only_host_inventory",
        "observed": observed,
        "assessment_execution_verified": False,
        "database_isolation_verified": False,
        "credential_parity_verified": False,
        "aws_cost_limit_verified": False,
        "readiness_decision": "not_evaluated",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rootless-socket", type=Path, help="Explicit existing /run/user/<uid>/docker.sock")
    args = parser.parse_args()
    report = collect(args.rootless_socket)
    print(json.dumps(report, sort_keys=True))
    return 0 if all(report["observed"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
