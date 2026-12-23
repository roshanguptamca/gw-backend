"""Verify the pinned worker launch template without launching an instance."""

import base64
import binascii
import hashlib
import json
import os
import re
import subprocess
import sys
from decimal import Decimal, InvalidOperation

TEMPLATE_ID = "lt-084263eca0ebfea92"
TEMPLATE_VERSION = 5
IMAGE_ID = "ami-08c2276ddb0b858b2"
SUBNET_ID = "subnet-01e3e04e885446909"
SECURITY_GROUP_ID = "sg-065d63e2767ab9186"
INSTANCE_PROFILE = "securewise-prod-worker-profile"
REQUIRED_TAGS = {
    "Project": "SecureWise",
    "Environment": "production",
    "Name": "securewise-prod-worker-01",
}


class TemplateValidationError(ValueError):
    pass


def _require(condition, detail):
    if not condition:
        raise TemplateValidationError(detail)


def validate_launch_template(response, approved_bootstrap_sha256):
    _require(
        isinstance(approved_bootstrap_sha256, str) and re.fullmatch(r"[0-9a-f]{64}", approved_bootstrap_sha256),
        "An independently approved bootstrap SHA-256 is required.",
    )
    try:
        versions = response["LaunchTemplateVersions"]
        _require(isinstance(versions, list) and len(versions) == 1, "Expected exactly one launch template version.")
        version = versions[0]
        _require(
            version["LaunchTemplateId"] == TEMPLATE_ID and version["VersionNumber"] == TEMPLATE_VERSION,
            "The launch template ID or version is not approved.",
        )
        data = version["LaunchTemplateData"]
        _require(
            data["ImageId"] == IMAGE_ID and data["InstanceType"] == "r6a.large", "Unexpected AMI or instance type."
        )
        metadata = data["MetadataOptions"]
        _require(
            metadata["HttpTokens"] == "required"
            and metadata["HttpEndpoint"] == "enabled"
            and metadata["HttpPutResponseHopLimit"] == 1,
            "IMDSv2 settings are not approved.",
        )
        profile = data["IamInstanceProfile"]
        _require(
            profile.get("Name") == INSTANCE_PROFILE
            or profile.get("Arn") == f"arn:aws:iam::825834484046:instance-profile/{INSTANCE_PROFILE}",
            "Unexpected instance profile.",
        )
        interfaces = data["NetworkInterfaces"]
        _require(isinstance(interfaces, list) and len(interfaces) == 1, "Unexpected network interfaces.")
        interface = interfaces[0]
        _require(
            interface["DeviceIndex"] == 0
            and interface["SubnetId"] == SUBNET_ID
            and interface["Groups"] == [SECURITY_GROUP_ID]
            and interface["AssociatePublicIpAddress"] is True,
            "Unexpected worker network configuration.",
        )
        spot = data["InstanceMarketOptions"]
        spot_options = spot["SpotOptions"]
        _require(
            spot["MarketType"] == "spot"
            and spot_options["SpotInstanceType"] == "one-time"
            and spot_options["InstanceInterruptionBehavior"] == "terminate"
            and Decimal(str(spot_options["MaxPrice"])) == Decimal("0.075"),
            "Unexpected Spot instance configuration.",
        )
        mappings = data["BlockDeviceMappings"]
        _require(isinstance(mappings, list) and len(mappings) == 1, "Unexpected worker block devices.")
        volume = mappings[0]["Ebs"]
        _require(
            volume["VolumeSize"] == 40
            and volume["VolumeType"] == "gp3"
            and volume["Encrypted"] is True
            and volume["DeleteOnTermination"] is True,
            "Unexpected worker storage configuration.",
        )
        tags = [entry for entry in data["TagSpecifications"] if entry["ResourceType"] == "instance"]
        _require(len(tags) == 1, "Expected one instance tag specification.")
        tag_values = {item["Key"]: item["Value"] for item in tags[0]["Tags"]}
        _require(
            len(tag_values) == len(tags[0]["Tags"])
            and all(tag_values.get(key) == value for key, value in REQUIRED_TAGS.items()),
            "Worker tags do not match.",
        )
        try:
            bootstrap = base64.b64decode(data["UserData"], validate=True)
        except ValueError as exc:
            raise TemplateValidationError("Launch template bootstrap encoding is invalid.") from exc
        _require(
            bool(bootstrap) and hashlib.sha256(bootstrap).hexdigest() == approved_bootstrap_sha256,
            "Worker bootstrap is not the independently approved content.",
        )
    except (KeyError, TypeError, binascii.Error, InvalidOperation) as exc:
        raise TemplateValidationError("Launch template data is incomplete or invalid.") from exc


def main():
    approved_digest = os.environ.get("SECUREWISE_APPROVED_BOOTSTRAP_SHA256", "")
    if not re.fullmatch(r"[0-9a-f]{64}", approved_digest):
        print("An independently approved bootstrap SHA-256 is required.", file=sys.stderr)
        return 1
    try:
        result = subprocess.run(
            [
                "aws",
                "ec2",
                "describe-launch-template-versions",
                "--region",
                "eu-central-1",
                "--launch-template-id",
                TEMPLATE_ID,
                "--versions",
                str(TEMPLATE_VERSION),
                "--output",
                "json",
                "--no-cli-pager",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )
        validate_launch_template(json.loads(result.stdout), approved_digest)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, TemplateValidationError) as exc:
        print(f"Launch template validation failed: {type(exc).__name__}.", file=sys.stderr)
        return 1
    print("Pinned SecureWise launch template and approved bootstrap verified; no instance was launched.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
