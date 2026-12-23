import json
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts import reconcile_securewise_worker as reconcile


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://pipelines.actions.githubusercontent.com/token",
        "https://attacker.example/token",
        "https://pipelines.actions.githubusercontent.com.attacker.example/token",
        "https://attacker@pipelines.actions.githubusercontent.com/token",
        "https://pipelines.actions.githubusercontent.com:8443/token",
        "https://pipelines.actions.githubusercontent.com:invalid/token",
    ],
)
def test_oidc_credentials_are_never_sent_to_untrusted_endpoints(monkeypatch, endpoint):
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", endpoint)
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "synthetic-secret")
    monkeypatch.setattr(reconcile, "_request", lambda *args, **kwargs: pytest.fail("unexpected request"))
    with pytest.raises(RuntimeError):
        reconcile._oidc_token(reconcile.API_AUDIENCE)


def test_oidc_request_uses_exact_audience_and_does_not_log_credentials(monkeypatch, capsys):
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://pipelines.actions.githubusercontent.com/token?x=1")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "synthetic-secret")
    captured = []

    def request(req, timeout=30):
        captured.append(req)
        return {"value": "synthetic-oidc-token"}

    monkeypatch.setattr(reconcile, "_request", request)
    assert reconcile._oidc_token(reconcile.API_AUDIENCE) == "synthetic-oidc-token"
    assert parse_qs(urlsplit(captured[0].full_url).query) == {"x": ["1"], "audience": [reconcile.API_AUDIENCE]}
    assert captured[0].get_header("Authorization") == "Bearer synthetic-secret"
    assert "synthetic-secret" not in repr(capsys.readouterr())


def test_missing_worker_is_reconciled_without_launching(monkeypatch):
    calls = []

    def lifecycle(action, *, aws=False):
        calls.append((action, aws))
        return "running" if action == "status" else "termination_unknown"

    monkeypatch.setattr(reconcile, "_lifecycle", lifecycle)
    assert reconcile.reconcile_missing_worker() == "termination_unknown"
    assert calls == [("status", False), ("reconcile_termination", True)]


@pytest.mark.parametrize("state", ["unknown", "terminated", "provisioning_unknown"])
def test_unresolved_or_terminated_state_never_launches_or_reconciles_again(monkeypatch, state):
    calls = []
    monkeypatch.setattr(reconcile, "_lifecycle", lambda action, **kwargs: calls.append(action) or state)
    assert reconcile.reconcile_missing_worker() == state
    assert calls == ["status"]


def test_lifecycle_request_uses_separate_oidc_tokens_without_sending_them_in_body(monkeypatch):
    requests = []
    monkeypatch.setattr(reconcile, "_oidc_token", lambda audience: f"token-for-{audience}")

    def request(req, timeout=30):
        requests.append(req)
        return {"state": "terminated"}

    monkeypatch.setattr(reconcile, "_request", request)
    assert reconcile._lifecycle("reconcile_termination", aws=True) == "terminated"
    assert requests[0].full_url == reconcile.API_URL
    assert json.loads(requests[0].data) == {"action": "reconcile_termination"}
    assert requests[0].get_header("Authorization") == f"Bearer token-for-{reconcile.API_AUDIENCE}"
    assert requests[0].get_header("X-securewise-aws-oidc-token") == f"token-for-{reconcile.AWS_AUDIENCE}"
