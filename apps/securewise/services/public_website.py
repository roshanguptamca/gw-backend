"""Opt-in public HTTPS metadata checks; intentionally not penetration tests."""

from __future__ import annotations

import http.client
import ipaddress
import os
import socket
import ssl
import threading
from datetime import timedelta
from urllib.parse import urlsplit

from django.utils import timezone

from .url_security import URLSecurityError, parse_https_url, resolve_public_addresses, worker_has_url_egress

MARKER = "public_https_metadata"
CAPABILITY = MARKER
HEADERS = (
    "strict-transport-security",
    "content-security-policy",
    "x-content-type-options",
    "referrer-policy",
    "permissions-policy",
    "x-frame-options",
)


def enabled():
    return os.environ.get("SECUREWISE_PUBLIC_HTTPS_CHECKS_ENABLED", "").lower() == "true"


def canonical_url(value):
    """Only DNS names and the HTTPS origin root; never arbitrary request paths."""
    if not isinstance(value, str) or len(value) > 200 or any(ord(c) < 33 or ord(c) == 127 for c in value):
        raise URLSecurityError("Enter a public HTTPS origin, for example https://example.com/.")
    _, host, port, path = parse_https_url(value)
    parsed = urlsplit(value)
    if port != 443 or parsed.path not in ("", "/") or path != "/" or "." not in host:
        raise URLSecurityError("Only a public HTTPS hostname on port 443, with no path, is supported.")
    if host.endswith((".localhost", ".local", ".internal", ".invalid", ".test", ".onion", ".home.arpa")):
        raise URLSecurityError("Only public DNS hostnames are supported.")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise URLSecurityError("IP literals are not supported.")
    canonical = f"https://{host}/"
    if len(canonical) > 200:
        raise URLSecurityError("Public HTTPS hostname is too long.")
    return canonical


def is_public_check(scan):
    metadata = getattr(scan, "scanner_metadata", None) or {}
    return isinstance(metadata, dict) and metadata.get(MARKER) is True


def valid_public_check(scan):
    if not (
        is_public_check(scan)
        and scan.scan_type == "dast"
        and not scan.repository_id
        and not scan.testing_authorization_id
        and not scan.api_spec_url
        and not scan.docker_image
        and not scan.policy_id
        and not scan.bypass_quality_gate
    ):
        return False
    try:
        return canonical_url(scan.target_url) == scan.target_url
    except URLSecurityError:
        return False


def public_worker_available(registrations=None):
    """Check all fresh workers, not just the registration with the newest heartbeat."""
    if registrations is None:
        from apps.securewise.models import SecureWiseWorkerRegistration

        registrations = SecureWiseWorkerRegistration.objects.filter(
            status="online", last_seen_at__gte=timezone.now() - timedelta(seconds=45)
        )
    return any(
        {"dast", "url_egress_restricted", CAPABILITY} <= set(item.capabilities or [])
        and (item.metrics or {}).get("worker_profile") == "website_passive"
        for item in registrations
        if isinstance(item.metrics, dict)
    )


def public_https_readiness(active_workers=None):
    """Explain the submission gate without exposing worker identities or database details."""
    feature_enabled = enabled()
    worker_ready = public_worker_available(active_workers)
    blockers = []
    if not feature_enabled:
        blockers.append({"code": "feature_disabled", "message": "Public HTTPS checks are disabled on the API."})
    if not worker_ready:
        blockers.append(
            {
                "code": "no_public_https_worker",
                "message": "No fresh dedicated website worker advertises protected public HTTPS checks.",
            }
        )
    return {
        "feature_enabled": feature_enabled,
        "worker_ready": worker_ready,
        "ready": not blockers,
        "blockers": blockers,
    }


def inspect_origin(url, *, worker_id):
    """One HEAD request; no body, credential, cookie, redirect, payload or retry."""
    from apps.securewise.models import SecureWiseWorkerRegistration

    from .worker_profile import is_website_passive_worker

    if not worker_id or not enabled() or not is_website_passive_worker() or not worker_has_url_egress(worker_id):
        raise URLSecurityError("Protected public-check worker is unavailable.")
    registration = SecureWiseWorkerRegistration.objects.filter(
        worker_id=worker_id, status="online", last_seen_at__gte=timezone.now() - timedelta(seconds=45)
    ).first()
    if registration is None or CAPABILITY not in (registration.capabilities or []):
        raise URLSecurityError("Protected public-check worker is unavailable.")
    url = canonical_url(url)
    host = urlsplit(url).hostname
    addresses = resolve_public_addresses(host)
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback:
            raise URLSecurityError("Target resolves to a forbidden network address.")
    context = ssl.create_default_context()
    ip = addresses[0]

    class PinnedConnection(http.client.HTTPSConnection):
        def connect(self):
            raw = socket.create_connection((ip, 443), timeout=5)
            try:
                self.sock = context.wrap_socket(raw, server_hostname=host)
            except Exception:
                raw.close()
                raise

    connection = PinnedConnection(host, 443, timeout=5, context=context)

    # Enforce a wall-clock deadline on headers even if the server drip-feeds them.
    def abort():
        sock = connection.sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    timer = threading.Timer(12, abort)
    timer.daemon = True
    timer.start()
    try:
        connection.request("HEAD", "/", headers={"Host": host, "Connection": "close"})
        response = connection.getresponse()
        names = {name.lower() for name, _ in response.getheaders()}
        return {
            "http_status": response.status,
            "tls_certificate_validated": True,
            "headers_present": {name: name in names for name in HEADERS},
            "redirect_followed": False,
            "requests_sent": 1,
        }
    finally:
        timer.cancel()
        connection.close()


def execute_public_check(scan, worker_id):
    """Persist metadata only; never generate or auto-resolve security findings."""
    lease_guard = getattr(scan, "_securewise_lease_guard", lambda: None)
    from apps.securewise.models import (
        SecureWiseAuditLog,
        SecureWiseMembership,
        SecureWiseScan,
        SecureWiseWorkerRegistration,
    )
    from apps.securewise.permissions import WRITE_ROLES

    started = timezone.now()
    # Do not execute unclaimed, cancelled, replayed or malformed records.
    if (
        not valid_public_check(scan)
        or scan.status != "worker_claimed"
        or not SecureWiseWorkerRegistration.objects.filter(
            worker_id=worker_id, active_job_id=str(scan.id), active_job_type="scan", status="online"
        ).exists()
    ):
        return
    lease_guard()
    if not SecureWiseScan.objects.filter(id=scan.id, status="worker_claimed").update(
        status="running", started_at=started, progress=0
    ):
        return
    result = {}
    error = ""
    try:
        membership_allowed = (
            bool(scan.triggered_by_id)
            and SecureWiseMembership.objects.filter(
                organization_id=scan.organization_id,
                user_id=scan.triggered_by_id,
                role__in=WRITE_ROLES,
            ).exists()
        )
        if not membership_allowed or scan.project.organization_id != scan.organization_id:
            raise URLSecurityError("Project access is no longer authorized.")
        lease_guard()
        result = inspect_origin(scan.target_url, worker_id=worker_id)
    except (URLSecurityError, OSError, http.client.HTTPException, ValueError):
        # Never include arbitrary server headers, bodies or network exception details.
        error = "Public HTTPS metadata could not be collected safely."
    completed = timezone.now()
    lease_guard()
    if SecureWiseScan.objects.filter(id=scan.id, status="running").update(
        status="failed" if error else "completed_partial",
        progress=100,
        completed_at=completed,
        worker_claimed_at=None,
        duration_seconds=int((completed - started).total_seconds()),
        error_message=error,
        scanner_metadata={
            MARKER: True,
            "execution_mode": MARKER,
            "active_tests": False,
            "public_https_result": result,
            "execution": {
                "worker_id": worker_id[:120],
                "started_at": started.isoformat(),
                "completed_at": completed.isoformat(),
            },
        },
        updated_at=completed,
    ):
        SecureWiseAuditLog.objects.create(
            organization_id=scan.organization_id,
            user_id=scan.triggered_by_id,
            event="scan_failed" if error else "scan_completed",
            target_type="SecureWiseScan",
            target_id=str(scan.id),
            detail={"mode": MARKER, "status": "failed" if error else "completed_partial"},
        )
