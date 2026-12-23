"""Reconcile a missing worker through the restricted lifecycle API."""

import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

API_URL = "https://api.guidewisey.com/api/securewise/internal/worker-lifecycle/"
API_AUDIENCE = "https://api.guidewisey.com/securewise-worker-lifecycle"
AWS_AUDIENCE = "sts.amazonaws.com"
_STATES = {
    "unknown",
    "running",
    "draining",
    "terminating",
    "termination_unknown",
    "terminated",
    "provisioning",
    "provisioning_unknown",
}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = build_opener(ProxyHandler({}), _NoRedirect())


def _request(request, timeout=30):
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            raw = response.read(65537)
        if len(raw) > 65536:
            raise RuntimeError("The lifecycle service response was too large.")
        data = json.loads(raw)
    except HTTPError as exc:
        raise RuntimeError(f"Lifecycle request failed with HTTP {exc.code}.") from None
    except (OSError, URLError, ValueError):
        raise RuntimeError("Lifecycle request could not be completed.") from None
    if not isinstance(data, dict):
        raise RuntimeError("The lifecycle service returned an invalid response.")
    return data


def _oidc_token(audience):
    try:
        endpoint = urlsplit(os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL", ""))
        port = endpoint.port
    except ValueError:
        raise RuntimeError("GitHub Actions OIDC identity is unavailable.") from None
    request_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "")
    if (
        endpoint.scheme != "https"
        or not endpoint.hostname
        or not endpoint.hostname.endswith(".actions.githubusercontent.com")
        or endpoint.username is not None
        or endpoint.password is not None
        or port not in (None, 443)
        or endpoint.fragment
        or not request_token
    ):
        raise RuntimeError("GitHub Actions OIDC identity is unavailable.")
    query = [(key, value) for key, value in parse_qsl(endpoint.query, keep_blank_values=True) if key != "audience"]
    query.append(("audience", audience))
    url = urlunsplit((endpoint.scheme, endpoint.netloc, endpoint.path, urlencode(query), ""))
    response = _request(Request(url, headers={"Authorization": f"Bearer {request_token}"}))
    token = response.get("value")
    if not isinstance(token, str) or not 1 <= len(token) <= 16384:
        raise RuntimeError("GitHub Actions returned an invalid identity token.")
    return token


def _lifecycle(action, *, aws=False):
    headers = {
        "Authorization": f"Bearer {_oidc_token(API_AUDIENCE)}",
        "Content-Type": "application/json",
    }
    if aws:
        headers["X-SecureWise-AWS-OIDC-Token"] = _oidc_token(AWS_AUDIENCE)
    response = _request(Request(API_URL, data=json.dumps({"action": action}).encode(), headers=headers), timeout=90)
    state = response.get("state")
    if state not in _STATES:
        raise RuntimeError("The lifecycle service returned an invalid worker state.")
    return state


def reconcile_missing_worker():
    state = _lifecycle("status")
    if state in {"running", "draining", "terminating", "termination_unknown"}:
        state = _lifecycle("reconcile_termination", aws=True)
    return state


def main():
    try:
        state = reconcile_missing_worker()
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
            summary.write(
                f"- Lifecycle reconciliation: `{state}`. Provisioning remains disabled; no worker was launched.\n"
            )
    except (KeyError, OSError, RuntimeError) as exc:
        print(f"::error::Worker lifecycle reconciliation failed: {exc}", file=sys.stderr)
        return 1
    print(f"Worker lifecycle state: {state}; provisioning remains disabled.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
