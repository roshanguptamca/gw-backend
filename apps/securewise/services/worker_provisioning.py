"""Restricted GitHub App dispatch for the production worker workflow."""

from __future__ import annotations

import os
import re
import time

import jwt
import requests

_API = "https://api.github.com"
_INSTALLATION_REPOSITORY = "gw-backend"
_MAX_ATTEMPTS = 3
_WORKFLOW_URL = f"{_API}/repos/roshanguptamca/gw-backend/actions/workflows/securewise-worker-deployment.yml/dispatches"
_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "SecureWise-Worker-Provisioner",
}


class WorkerProvisioningError(RuntimeError):
    """Provisioning could not be dispatched."""


class WorkerProvisioningUncertain(WorkerProvisioningError):
    """A dispatch may have succeeded and must be reconciled before retrying."""


def _retry_delay(response, attempt: int) -> int | None:
    delay = 2**attempt
    if response is not None and response.status_code == 429:
        retry_after = getattr(response, "headers", {}).get("Retry-After")
        if retry_after is not None:
            if (
                not isinstance(retry_after, str)
                or not re.fullmatch(r"[0-9]{1,3}", retry_after)
                or int(retry_after) > 30
            ):
                return None
            delay = max(delay, int(retry_after))
    return delay


def _configuration() -> tuple[str, str, str]:
    app_id = os.environ.get("SECUREWISE_PROVISIONER_GITHUB_APP_ID", "")
    installation_id = os.environ.get("SECUREWISE_PROVISIONER_GITHUB_INSTALLATION_ID", "")
    private_key = os.environ.get("SECUREWISE_PROVISIONER_GITHUB_PRIVATE_KEY", "").replace("\\n", "\n")
    if not re.fullmatch(r"[1-9][0-9]*", app_id) or not re.fullmatch(r"[1-9][0-9]*", installation_id) or not private_key:
        raise WorkerProvisioningError("The dedicated worker provisioning GitHub App is not configured.")
    return app_id, installation_id, private_key


def _app_token(app_id: str, private_key: str) -> str:
    now = int(time.time())
    try:
        return jwt.encode({"iat": now - 60, "exp": now + 540, "iss": app_id}, private_key, algorithm="RS256")
    except (jwt.PyJWTError, ValueError, TypeError):
        raise WorkerProvisioningError("The worker provisioning GitHub App key is invalid.") from None


def _installation_token(app_token: str, installation_id: str) -> str:
    response = None
    for attempt in range(_MAX_ATTEMPTS):
        try:
            response = requests.post(
                f"{_API}/app/installations/{installation_id}/access_tokens",
                headers={**_HEADERS, "Authorization": f"Bearer {app_token}"},
                json={
                    "repositories": [_INSTALLATION_REPOSITORY],
                    "permissions": {"actions": "write", "metadata": "read"},
                },
                timeout=(5, 15),
                allow_redirects=False,
            )
        except requests.RequestException:
            response = None
        if response is not None and response.status_code not in {429, 500, 502, 503, 504}:
            break
        if attempt + 1 < _MAX_ATTEMPTS:
            delay = _retry_delay(response, attempt)
            if delay is None:
                break
            time.sleep(delay)
    if response is None:
        raise WorkerProvisioningError("Could not obtain a worker provisioning installation token.")
    if response.status_code != 201:
        raise WorkerProvisioningError(
            f"GitHub rejected the worker provisioning installation token ({response.status_code})."
        )
    try:
        token = response.json().get("token")
    except (ValueError, AttributeError):
        raise WorkerProvisioningError("GitHub returned an invalid worker provisioning installation token.") from None
    if not isinstance(token, str) or not token:
        raise WorkerProvisioningError("GitHub returned an invalid worker provisioning installation token.")
    return token


def dispatch_worker_deployment() -> None:
    """Dispatch only the production workflow; ambiguous outcomes require reconciliation."""
    app_id, installation_id, private_key = _configuration()
    app_token = _app_token(app_id, private_key)
    token = _installation_token(app_token, installation_id)
    for attempt in range(_MAX_ATTEMPTS):
        try:
            response = requests.post(
                _WORKFLOW_URL,
                headers={**_HEADERS, "Authorization": f"Bearer {token}"},
                json={"ref": "main"},
                timeout=(5, 15),
                allow_redirects=False,
            )
        except requests.RequestException:
            raise WorkerProvisioningUncertain("The worker workflow dispatch result is unknown.") from None
        if response.status_code != 429 or attempt + 1 == _MAX_ATTEMPTS:
            break
        delay = _retry_delay(response, attempt)
        if delay is None:
            break
        time.sleep(delay)
    if response.status_code == 204:
        return
    if response.status_code >= 500:
        raise WorkerProvisioningUncertain("The worker workflow dispatch result is unknown.")
    raise WorkerProvisioningError(f"GitHub rejected the worker workflow dispatch ({response.status_code}).")
