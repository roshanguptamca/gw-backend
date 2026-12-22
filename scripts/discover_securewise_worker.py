"""Discover an existing tagged SecureWise worker without creating resources."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path


def select_worker(response):
    instances = [instance for reservation in response["Reservations"] for instance in reservation["Instances"]]
    if len(instances) > 1:
        raise ValueError("Multiple tagged workers exist; administrator investigation is required.")
    if not instances:
        return None, "No tagged worker exists."
    instance = instances[0]
    instance_id = instance["InstanceId"]
    if not re.fullmatch(r"i-[0-9a-f]{8}(?:[0-9a-f]{9})?", instance_id):
        raise ValueError("EC2 returned an invalid instance ID.")
    state = instance["State"]["Name"]
    if state != "running":
        return None, f"Tagged worker is {state}; starting it is not configured safely."
    return instance_id, "Running tagged worker discovered."


def main():
    command = [
        "aws",
        "ec2",
        "describe-instances",
        "--filters",
        "Name=tag:Project,Values=SecureWise",
        "Name=tag:Environment,Values=production",
        "Name=tag:Name,Values=securewise-prod-worker-01",
        "Name=instance-state-name,Values=pending,running,stopping,stopped",
        "--output",
        "json",
    ]
    try:
        result = subprocess.run(command, check=True, capture_output=True, text=True, timeout=60)
        instance_id, message = select_worker(json.loads(result.stdout))
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"::error::Worker discovery failed: {exc}", file=sys.stderr)
        return 1

    if not instance_id:
        print(f"::notice::{message}")
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
            summary.write(
                f"### SecureWise worker deployment deferred\n\n{message}\n"
                "Only an existing running worker can be deployed; starting or provisioning workers is not enabled.\n"
                f"Intended revision: `{os.environ['EXPECTED_REVISION']}`. Worker health was not checked.\n"
            )
        return 0
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.write(f"instance_id={instance_id}\n")
    print(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
