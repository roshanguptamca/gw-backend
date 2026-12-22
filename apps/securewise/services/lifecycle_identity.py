"""Verify GitHub Actions identity for the production lifecycle API."""

import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import jwt
from jwt import PyJWKClient, PyJWKClientError

ISSUER = "https://token.actions.githubusercontent.com"
AUDIENCE = "https://api.guidewisey.com/securewise-worker-lifecycle"
AWS_AUDIENCE = "sts.amazonaws.com"
_KEYS = PyJWKClient(f"{ISSUER}/.well-known/jwks", timeout=5)
_REQUIRED = (
    "iss",
    "aud",
    "sub",
    "iat",
    "nbf",
    "exp",
    "jti",
    "repository",
    "repository_id",
    "workflow_ref",
    "environment",
    "ref",
    "event_name",
    "run_id",
    "run_attempt",
)


class LifecycleAuthenticationError(ValueError):
    pass


class LifecycleIdentityUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class WorkflowIdentity:
    jti: str
    expires_at: datetime
    run_id: str
    run_attempt: str
    check_run_id: str


def verify_workflow_token(token: str, *, audience: str = AUDIENCE) -> WorkflowIdentity:
    if not isinstance(token, str) or not 1 <= len(token) <= 16384:
        raise LifecycleAuthenticationError("Invalid workflow identity.")
    try:
        signing_key = _KEYS.get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            issuer=ISSUER,
            audience=audience,
            options={"require": list(_REQUIRED), "strict_aud": True},
        )
    except PyJWKClientError:
        raise LifecycleIdentityUnavailable("Workflow identity verification is unavailable.") from None
    except jwt.PyJWTError:
        raise LifecycleAuthenticationError("Invalid workflow identity.") from None
    expected = {
        "sub": "repo:roshanguptamca/gw-backend:environment:Production",
        "repository": "roshanguptamca/gw-backend",
        "repository_id": "1150020639",
        "workflow_ref": "roshanguptamca/gw-backend/.github/workflows/securewise-worker-deployment.yml@refs/heads/main",
        "environment": "Production",
        "ref": "refs/heads/main",
    }
    if (
        any(claims.get(name) != value for name, value in expected.items())
        or claims.get("event_name") not in {"workflow_dispatch", "workflow_run"}
        or not isinstance(claims.get("jti"), str)
        or not re.fullmatch(r"[A-Za-z0-9._:-]{1,200}", claims["jti"])
        or not isinstance(claims.get("run_id"), str)
        or not re.fullmatch(r"[1-9][0-9]{0,31}", claims["run_id"])
        or not isinstance(claims.get("run_attempt"), str)
        or not re.fullmatch(r"[1-9][0-9]{0,15}", claims["run_attempt"])
        or (
            claims.get("check_run_id") is not None
            and (
                not isinstance(claims["check_run_id"], str)
                or not re.fullmatch(r"[1-9][0-9]{0,31}", claims["check_run_id"])
            )
        )
        or type(claims.get("iat")) is not int
        or type(claims.get("exp")) is not int
        or claims["exp"] - claims["iat"] > 600
        or claims["iat"] > time.time() + 30
    ):
        raise LifecycleAuthenticationError("Invalid workflow identity.")
    return WorkflowIdentity(
        jti=claims["jti"],
        expires_at=datetime.fromtimestamp(claims["exp"], tz=timezone.utc),
        run_id=claims["run_id"],
        run_attempt=claims["run_attempt"],
        check_run_id=claims.get("check_run_id") or "",
    )
