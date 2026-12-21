"""
SecureWise — repository validation service.

Checks public/private reachability before saving a SecureWiseRepository.
"""

from __future__ import annotations

import logging
import re
import subprocess
import ssl
import urllib.error
import urllib.request

import certifi
from cryptography.fernet import InvalidToken
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

PROVIDER_URL_MAP = {
    "github.com": "github",
    "gitlab.com": "gitlab",
    "bitbucket.org": "bitbucket",
    "dev.azure.com": "azure_devops",
}

_URL_RE = re.compile(r"^https?://[^\s/$.?#].[^\s]*$", re.IGNORECASE)


def detect_provider(url: str) -> str:
    """Detect Git provider from repository URL."""
    try:
        host = urlparse(url).hostname or ""
        for domain, provider in PROVIDER_URL_MAP.items():
            if domain in host:
                return provider
    except Exception:
        pass
    return "github"  # default


def normalize_url(url: str) -> str:
    """Strip trailing .git and whitespace."""
    return url.strip().rstrip("/").removesuffix(".git")


def validate_url_format(url: str) -> tuple[bool, str]:
    if not _URL_RE.match(url):
        return False, "Invalid repository URL format."
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, "Only http/https URLs are supported."
    return True, ""


def check_public_access(url: str) -> tuple[bool, str]:
    """
    Try git ls-remote without credentials.
    Returns (accessible: bool, message: str).
    """
    clone_url = url if url.endswith(".git") else url + ".git"
    try:
        result = subprocess.run(
            ["git", "ls-remote", "--heads", clone_url],
            capture_output=True,
            timeout=15,
        )
        if result.returncode == 0:
            return True, "Repository is publicly accessible."
        stderr = result.stderr.decode(errors="replace")
        if "not found" in stderr.lower() or "404" in stderr:
            return False, "Repository not found. Check the URL."
        return False, "Repository is not publicly accessible. Please connect a Git provider integration."
    except subprocess.TimeoutExpired:
        return False, "Repository check timed out."
    except FileNotFoundError:
        # git not installed — skip check in dev
        logger.warning("git binary not found; skipping ls-remote check")
        return True, "Repository access check skipped (git not available)."
    except Exception as exc:
        logger.exception("Repository access check failed")
        return False, f"Repository access check failed: {exc}"


def check_private_access(url: str, token: str) -> tuple[bool, str]:
    """
    Try git ls-remote with oauth2 token.
    Token is NEVER logged.
    """
    from urllib.parse import urlparse, urlunparse

    clone_url = url if url.endswith(".git") else url + ".git"
    parsed = urlparse(clone_url)
    authed = parsed._replace(netloc=f"oauth2:{token}@{parsed.netloc}")
    authed_url = urlunparse(authed)
    try:
        result = subprocess.run(
            ["git", "ls-remote", "--heads", authed_url],
            capture_output=True,
            timeout=15,
            env={"GIT_TERMINAL_PROMPT": "0"},
        )
        del token, authed_url  # remove from scope immediately
        if result.returncode == 0:
            return True, "Repository access verified using integration."
        return False, "Repository is private or token does not have read access."
    except subprocess.TimeoutExpired:
        return False, "Repository check timed out."
    except FileNotFoundError:
        logger.warning("git binary not found; skipping ls-remote check")
        return True, "Repository access check skipped (git not available)."
    except Exception as exc:
        logger.exception("Private repository access check failed")
        return False, f"Repository access check failed: {exc}"


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    """Do not forward authorization headers to a redirected destination."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def check_github_cloud_access(url: str, token: str) -> tuple[bool, str]:
    """Verify GitHub Contents: Read permission without putting a token in a Git URL."""
    try:
        parsed = urlparse(normalize_url(url))
        parts = parsed.path.strip("/").split("/")
        if (
            parsed.scheme != "https"
            or parsed.hostname != "github.com"
            or parsed.port not in (None, 443)
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or len(parts) != 2
            or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", part) or part in (".", "..") for part in parts)
        ):
            return False, "Use a canonical HTTPS GitHub repository URL."
    except ValueError:
        return False, "Invalid GitHub repository URL."

    if not token:
        return False, "No credential is stored for this integration."

    # The commits endpoint requires Contents: read, unlike /user or metadata alone.
    owner, repository = parts
    request = urllib.request.Request(
        f"https://api.github.com/repos/{owner}/{repository}/commits?per_page=1",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "SecureWise-SASP/1.0",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        context = ssl.create_default_context(cafile=certifi.where())
        opener = urllib.request.build_opener(_RejectRedirects(), urllib.request.HTTPSHandler(context=context))
        with opener.open(request, timeout=10) as response:
            if response.status == 200:
                return True, "GitHub repository contents read access verified."
            return False, "GitHub returned an unexpected repository access response."
    except urllib.error.HTTPError as error:
        if error.code == 401:
            return False, "GitHub rejected the credential (HTTP 401). Reconnect the integration."
        if error.code == 403:
            if error.headers and error.headers.get("X-RateLimit-Remaining") == "0":
                return False, "GitHub API rate limit reached. Retry after the reset."
            return False, "GitHub denied repository contents access (HTTP 403). Check token policy and Contents: Read."
        if error.code == 404:
            return False, "GitHub could not resolve the repository with this credential (HTTP 404)."
        if error.code == 409:
            return False, "GitHub repository has no usable commits yet (HTTP 409)."
        if error.code == 429:
            return False, "GitHub API rate limit reached. Retry later."
        if 300 <= error.code < 400:
            return False, "GitHub redirected the repository request. Verify the canonical repository URL."
        return False, f"GitHub repository access check failed (HTTP {error.code})."
    except (urllib.error.URLError, TimeoutError, OSError):
        return False, "Could not securely reach the GitHub API. Check server networking and TLS trust."


def check_integration_access(url: str, integration) -> tuple[bool, str]:
    """Bind the credential to its configured provider origin before attempting access."""
    try:
        requested = urlparse(url)
        configured = urlparse(integration.base_url)
        if (
            requested.scheme != "https"
            or configured.scheme != "https"
            or not requested.hostname
            or requested.hostname != configured.hostname
            or (requested.port or 443) != (configured.port or 443)
            or requested.username is not None
            or requested.password is not None
            or configured.username is not None
            or configured.password is not None
            or requested.query
            or requested.fragment
        ):
            return False, "Repository URL must use the configured integration's HTTPS provider origin."
    except ValueError:
        return False, "Invalid repository or integration URL."

    try:
        token = integration.get_token()
    except InvalidToken:
        return False, "Stored integration credential cannot be decrypted. Reconnect this integration."
    if not token:
        return False, "No credential is stored for this integration."

    if integration.provider == "github" and requested.hostname == "github.com":
        return check_github_cloud_access(url, token)
    return check_private_access(url, token)
