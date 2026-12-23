import base64
import copy
import hashlib
import json
from types import SimpleNamespace

import pytest

from scripts import validate_securewise_launch_template as template

BOOTSTRAP = b"synthetic reviewed bootstrap"
DIGEST = hashlib.sha256(BOOTSTRAP).hexdigest()


@pytest.fixture
def version():
    return {
        "LaunchTemplateVersions": [
            {
                "LaunchTemplateId": template.TEMPLATE_ID,
                "VersionNumber": 5,
                "LaunchTemplateData": {
                    "ImageId": template.IMAGE_ID,
                    "InstanceType": "r6a.large",
                    "MetadataOptions": {
                        "HttpTokens": "required",
                        "HttpEndpoint": "enabled",
                        "HttpPutResponseHopLimit": 1,
                    },
                    "IamInstanceProfile": {"Name": template.INSTANCE_PROFILE},
                    "NetworkInterfaces": [
                        {
                            "DeviceIndex": 0,
                            "SubnetId": template.SUBNET_ID,
                            "Groups": [template.SECURITY_GROUP_ID],
                            "AssociatePublicIpAddress": True,
                        }
                    ],
                    "InstanceMarketOptions": {
                        "MarketType": "spot",
                        "SpotOptions": {
                            "SpotInstanceType": "one-time",
                            "InstanceInterruptionBehavior": "terminate",
                            "MaxPrice": "0.075",
                        },
                    },
                    "BlockDeviceMappings": [
                        {
                            "Ebs": {
                                "VolumeSize": 40,
                                "VolumeType": "gp3",
                                "Encrypted": True,
                                "DeleteOnTermination": True,
                            }
                        }
                    ],
                    "TagSpecifications": [
                        {
                            "ResourceType": "instance",
                            "Tags": [{"Key": key, "Value": value} for key, value in template.REQUIRED_TAGS.items()],
                        }
                    ],
                    "UserData": base64.b64encode(BOOTSTRAP).decode(),
                },
            }
        ]
    }


def test_approved_template_and_bootstrap_are_accepted(version):
    template.validate_launch_template(version, DIGEST)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("ImageId", "ami-unapproved"),
        ("InstanceType", "t3.micro"),
        ("UserData", base64.b64encode(b"unreviewed").decode()),
        ("UserData", "\N{SNOWMAN}"),
        ("MetadataOptions", {"HttpTokens": "optional", "HttpEndpoint": "enabled", "HttpPutResponseHopLimit": 1}),
        ("IamInstanceProfile", {"Name": "unapproved"}),
        ("NetworkInterfaces", []),
        ("InstanceMarketOptions", {}),
        ("BlockDeviceMappings", [{"Ebs": {"VolumeSize": 40, "VolumeType": "gp3", "Encrypted": False}}]),
        ("TagSpecifications", []),
    ],
)
def test_unapproved_or_incomplete_template_fails_closed(version, field, value):
    modified = copy.deepcopy(version)
    modified["LaunchTemplateVersions"][0]["LaunchTemplateData"][field] = value
    with pytest.raises(template.TemplateValidationError):
        template.validate_launch_template(modified, DIGEST)


@pytest.mark.parametrize("digest", ["", "not-a-digest", "a" * 63, "A" * 64])
def test_bootstrap_digest_must_be_explicitly_approved(version, digest):
    with pytest.raises(template.TemplateValidationError):
        template.validate_launch_template(version, digest)


def test_validation_command_never_launches_or_prints_bootstrap(version, monkeypatch, capsys):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(stdout=json.dumps(version))

    monkeypatch.setenv("SECUREWISE_APPROVED_BOOTSTRAP_SHA256", DIGEST)
    monkeypatch.setattr(template.subprocess, "run", run)
    assert template.main() == 0
    assert calls[0][:3] == ["aws", "ec2", "describe-launch-template-versions"]
    assert calls[0][calls[0].index("--versions") + 1] == "5"
    assert BOOTSTRAP.decode() not in capsys.readouterr().out


def test_missing_bootstrap_approval_does_not_call_aws(monkeypatch, capsys):
    monkeypatch.delenv("SECUREWISE_APPROVED_BOOTSTRAP_SHA256", raising=False)
    monkeypatch.setattr(template.subprocess, "run", lambda *args, **kwargs: pytest.fail("AWS must not be called"))
    assert template.main() == 1
    assert "approved bootstrap" in capsys.readouterr().err


def test_invalid_bootstrap_is_not_exposed_in_error(version, monkeypatch, capsys):
    monkeypatch.setenv("SECUREWISE_APPROVED_BOOTSTRAP_SHA256", "0" * 64)
    monkeypatch.setattr(template.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=json.dumps(version)))
    assert template.main() == 1
    captured = capsys.readouterr()
    assert BOOTSTRAP.decode() not in captured.err
    assert BOOTSTRAP.decode() not in captured.out
