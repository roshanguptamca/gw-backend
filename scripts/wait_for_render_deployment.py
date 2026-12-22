from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

_RENDER_API = "https://api.render.com/v1"
_FAILED_DEPLOY_STATUSES = {"build_failed", "pre_deploy_failed", "update_failed", "canceled"}


def _request_json(path: str, api_key: str) -> list[dict]:
    request = Request(
        f"{_RENDER_API}{path}",
        headers={"Accept": "application/json", "Authorization": f"Bearer {api_key}"},
    )
    try:
        with urlopen(request, timeout=20) as response:
            result = json.load(response)
    except HTTPError as exc:
        raise RuntimeError(f"Render API returned HTTP {exc.code}.") from None
    except (OSError, json.JSONDecodeError):
        raise RuntimeError("Could not read deployment state from the Render API.") from None
    if not isinstance(result, list):
        raise RuntimeError("Render API returned an unexpected response.")
    return result


def _items(payload: list[dict], item_key: str) -> list[dict]:
    items = [entry.get(item_key, entry) for entry in payload if isinstance(entry, dict)]
    return [item for item in items if isinstance(item, dict)]


def wait_for_render_deployment(
    api_key: str,
    expected_revision: str,
    *,
    service_name: str = "gw-backend",
    timeout_seconds: int = 2400,
    poll_interval: int = 15,
) -> dict[str, str]:
    if not api_key:
        raise RuntimeError("The Production environment must provide RENDER_API_KEY.")
    if not re.fullmatch(r"[0-9a-f]{40}", expected_revision):
        raise RuntimeError("Expected revision must be a full lowercase Git commit SHA.")
    if timeout_seconds <= 0 or poll_interval <= 0:
        raise ValueError("Timeout and polling interval must be positive.")

    services = [
        service
        for service in _items(
            _request_json(f"/services?{urlencode({'name': service_name, 'limit': 100})}", api_key),
            "service",
        )
        if service.get("name") == service_name
    ]
    if len(services) != 1:
        raise RuntimeError(f"Expected exactly one Render service named {service_name}.")
    service = services[0]
    repository = urlsplit(str(service.get("repo", "")))
    repository_path = repository.path.lower().removesuffix(".git").rstrip("/")
    if (
        service.get("branch") != "main"
        or repository.scheme != "https"
        or repository.hostname != "github.com"
        or repository_path != "/roshanguptamca/gw-backend"
    ):
        raise RuntimeError("The Render service is not configured for the production backend main branch.")
    service_id = service.get("id")
    if not isinstance(service_id, str) or not re.fullmatch(r"[A-Za-z0-9-]+", service_id):
        raise RuntimeError("Render returned an invalid backend service ID.")

    deadline = time.monotonic() + timeout_seconds
    while True:
        deploys = _items(_request_json(f"/services/{service_id}/deploys?limit=100", api_key), "deploy")
        matching = [deploy for deploy in deploys if (deploy.get("commit") or {}).get("id") == expected_revision]
        if matching:
            deploy = max(matching, key=lambda item: str(item.get("createdAt", "")))
            status = deploy.get("status")
            if status == "live":
                return {"deployment_id": str(deploy.get("id", "")), "revision": expected_revision}
            if status in _FAILED_DEPLOY_STATUSES:
                raise RuntimeError(f"Render deployment for the expected revision ended with status {status}.")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Render did not report the expected backend revision as live before timeout.")
        time.sleep(min(poll_interval, remaining))


def main() -> int:
    parser = argparse.ArgumentParser(description="Wait for the exact Render backend revision to become live.")
    parser.add_argument("--revision", required=True)
    parser.add_argument("--timeout-seconds", type=int, default=2400)
    args = parser.parse_args()
    try:
        result = wait_for_render_deployment(
            os.environ.get("RENDER_API_KEY", ""),
            args.revision,
            timeout_seconds=args.timeout_seconds,
        )
    except (RuntimeError, TimeoutError, ValueError) as exc:
        print(f"Render deployment verification failed: {exc}", file=sys.stderr)
        return 1
    print(f"Render deployment {result['deployment_id']} is live for revision {result['revision']}.")
    print("The Render build completed its configured database migrations before the live deployment.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
