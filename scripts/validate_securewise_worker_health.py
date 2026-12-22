#!/usr/bin/env python3
"""Validate sanitized SecureWise worker health reports for SSM and CI."""

from __future__ import annotations

import argparse
import json
import re
import sys

REPORT_PREFIX = "SECUREWISE_WORKER_HEALTH="


def validate_reports(lines: list[str], expected_revision: str, expected_count: int) -> list[dict]:
    if not re.fullmatch(r"[0-9a-f]{40}", expected_revision):
        raise ValueError("Expected worker revision must be a full lowercase Git commit SHA.")

    reports = [line.partition("=")[2] for line in lines if line.startswith(REPORT_PREFIX)]
    if len(reports) != expected_count:
        raise ValueError(f"Expected {expected_count} SecureWise worker health report(s), got {len(reports)}.")

    validated = []
    for index, serialized in enumerate(reports, start=1):
        try:
            report = json.loads(serialized)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"SecureWise worker health report {index} is invalid JSON.") from exc
        if not isinstance(report, dict):
            raise ValueError(f"SecureWise worker health report {index} has an invalid structure.")

        capabilities = report.get("capabilities")
        isolation = report.get("isolation_capabilities")
        images = report.get("runtime_images")
        configuration = report.get("runtime_configuration")
        if (
            not isinstance(capabilities, list)
            or not all(isinstance(item, str) for item in capabilities)
            or not isinstance(isolation, list)
            or not all(isinstance(item, str) for item in isolation)
            or not isinstance(images, dict)
            or not all(isinstance(value, bool) for value in images.values())
            or not isinstance(configuration, dict)
            or not all(isinstance(value, bool) for value in configuration.values())
        ):
            raise ValueError(f"SecureWise worker health report {index} is missing capability or runtime details.")

        capability_set = set(capabilities)
        isolation_set = set(isolation)
        if report.get("worker_profile") != "standard":
            raise ValueError(f"SecureWise worker {index} is not using the unified standard profile.")
        if report.get("active_worker_count") != 1:
            raise ValueError(f"SecureWise worker {index} did not verify exactly one active worker process.")
        if report.get("credential_encryption_compatible") is not True:
            raise ValueError(f"SecureWise worker {index} credential-encryption compatibility was not verified.")
        if report.get("docker_available") is not True or "docker_rootless" not in isolation_set:
            raise ValueError(f"SecureWise worker {index} does not have a verified rootless Docker runtime.")
        if report.get("database_connected") is not True:
            raise ValueError(f"SecureWise worker {index} database connectivity was not verified.")
        if report.get("restricted_auth_table_access") != "verified":
            raise ValueError(f"SecureWise worker {index} database isolation was not verified.")
        if report.get("worker_revision") != expected_revision:
            raise ValueError(f"SecureWise worker {index} revision does not match the deployed commit.")
        required_capabilities = {"sast", "sca", "secrets", "iac", "api", "dast", "container", "playwright"}
        missing_capabilities = sorted(required_capabilities - capability_set)
        if missing_capabilities:
            raise ValueError(
                f"SecureWise worker {index} is missing required defensive capabilities: "
                f"{', '.join(missing_capabilities)}."
            )
        heartbeat_age = report.get("heartbeat_age_seconds")
        if type(heartbeat_age) is not int or not 0 <= heartbeat_age <= 45:
            raise ValueError(f"SecureWise worker {index} heartbeat is missing or stale.")
        if configuration.get("authenticated_api") and "autopentest_authenticated_api" not in capability_set:
            raise ValueError(f"SecureWise worker {index} API runtime is configured but not advertised as ready.")
        if configuration.get("browser") and "playwright" not in capability_set:
            raise ValueError(f"SecureWise worker {index} browser runtime is configured but not advertised as ready.")
        if "autopentest_authenticated_api" in capability_set and (
            images.get("api_request_runner") is not True or "docker_rootless" not in isolation_set
        ):
            raise ValueError(f"SecureWise worker {index} API capability lacks its image or rootless Docker.")
        if "playwright" in capability_set and (
            images.get("playwright") is not True or "docker_rootless" not in isolation_set
        ):
            raise ValueError(f"SecureWise worker {index} browser capability lacks its image or rootless Docker.")
        if "url_egress_restricted" in capability_set and report.get("host_egress_proof_fresh") is not True:
            raise ValueError(f"SecureWise worker {index} URL assessment lacks fresh host egress proof.")
        validated.append(report)

    return validated


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--expected-count", required=True, type=int, choices=(1,))
    args = parser.parse_args()

    try:
        reports = validate_reports(sys.stdin.read().splitlines(), args.expected_revision, args.expected_count)
    except ValueError as exc:
        parser.error(str(exc))

    print(f"Validated {len(reports)} SecureWise worker health report(s) for revision {args.expected_revision}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
