"""Use the existing GitHub OIDC deployment role for read-only EC2 reconciliation."""

import json

import boto3
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from apps.securewise.services.worker_ec2_inventory import ACCOUNT_ID, REGION, WorkerInventoryError

ROLE_ARN = f"arn:aws:iam::{ACCOUNT_ID}:role/SecureWiseGitHubDeployment"
_SUBJECT = "repo:roshanguptamca/gw-backend:environment:Production"
_READ_ONLY_POLICY = json.dumps(
    {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": ["ec2:DescribeInstances"],
                "Resource": "*",
                "Condition": {"StringEquals": {"aws:RequestedRegion": REGION}},
            }
        ],
    },
    separators=(",", ":"),
)
_CLIENT_CONFIG = Config(connect_timeout=3, read_timeout=6, retries={"total_max_attempts": 2})


class InventorySession:
    def __init__(self, session):
        self._session = session

    def client(self, name, *, region_name):
        if name not in {"ec2", "sts"} or region_name != REGION:
            raise WorkerInventoryError("AWS inventory access is not permitted.")
        return self._session.client(name, region_name=region_name, config=_CLIENT_CONFIG)


def assume_inventory_session(token: str, identity) -> InventorySession:
    session_name = f"securewise-{identity.run_id}-{identity.run_attempt}"
    if len(session_name) > 64:
        raise WorkerInventoryError("AWS inventory identity could not be verified.")
    try:
        sts = boto3.client(
            "sts",
            region_name=REGION,
            config=Config(
                signature_version=UNSIGNED,
                connect_timeout=3,
                read_timeout=6,
                retries={"total_max_attempts": 2},
            ),
        )
        response = sts.assume_role_with_web_identity(
            RoleArn=ROLE_ARN,
            RoleSessionName=session_name,
            WebIdentityToken=token,
            DurationSeconds=900,
            Policy=_READ_ONLY_POLICY,
        )
        expected_arn = f"arn:aws:sts::{ACCOUNT_ID}:assumed-role/SecureWiseGitHubDeployment/{session_name}"
        if (
            response["AssumedRoleUser"]["Arn"] != expected_arn
            or response["SubjectFromWebIdentityToken"] != _SUBJECT
            or response["Audience"] != "sts.amazonaws.com"
        ):
            raise WorkerInventoryError("AWS inventory identity could not be verified.")
        credentials = response["Credentials"]
        session = boto3.Session(
            aws_access_key_id=credentials["AccessKeyId"],
            aws_secret_access_key=credentials["SecretAccessKey"],
            aws_session_token=credentials["SessionToken"],
            region_name=REGION,
        )
    except (BotoCoreError, ClientError, KeyError, TypeError, ValueError):
        raise WorkerInventoryError("AWS inventory access could not be verified.") from None
    return InventorySession(session)
