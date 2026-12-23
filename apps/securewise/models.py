import base64
import hashlib
import uuid

from django.conf import settings
from django.core.validators import URLValidator
from django.db import models

from cryptography.fernet import Fernet


def _get_encryption_key():
    key = getattr(settings, "SECUREWISE_ENCRYPTION_KEY", None)
    if not key:
        # Fallback: derive from Django SECRET_KEY (dev only)
        raw = hashlib.sha256(settings.SECRET_KEY.encode()).digest()
        key = base64.urlsafe_b64encode(raw)
    if isinstance(key, str):
        key = key.encode()
    return key


def _get_fernet():
    return Fernet(_get_encryption_key())


def securewise_encryption_key_fingerprint():
    key = _get_encryption_key()
    Fernet(key)
    return hashlib.sha256(key).hexdigest()


# ---------------------------------------------------------------------------
# Choices
# ---------------------------------------------------------------------------

ROLE_CHOICES = [
    ("owner", "Owner"),
    ("admin", "Admin"),
    ("security_engineer", "Security Engineer"),
    ("developer", "Developer"),
    ("auditor", "Auditor"),
]

SCAN_STATUS_CHOICES = [
    ("pending", "Pending"),
    ("queued", "Queued"),
    ("worker_claimed", "Worker Claimed"),
    ("running", "Running"),
    ("cloning", "Cloning Repository"),
    ("running_sast", "Running SAST"),
    ("running_sca", "Running SCA"),
    ("running_secrets", "Running Secret Scan"),
    ("running_iac", "Running IaC Scan"),
    ("running_container", "Running Container Scan"),
    ("running_api", "Running API Scan"),
    ("running_dast", "Running DAST"),
    ("normalizing", "Normalizing Results"),
    ("completed", "Completed"),
    ("completed_with_warnings", "Completed with Warnings"),
    (
        "completed_partial",
        "Completed (Partial Coverage — fallback/passive engines only)",
    ),
    ("failed", "Failed"),
    ("cancelled", "Cancelled"),
]

ENGINE_CHOICES = [
    ("sast", "SAST"),
    ("sca", "SCA"),
    ("secrets", "Secret Scanning"),
    ("dast", "DAST"),
    ("iac", "IaC"),
    ("container", "Container"),
    ("api", "API Security"),
]

ENGINE_STATUS_CHOICES = [
    ("pending", "Pending"),
    ("running", "Running"),
    ("completed", "Completed"),
    ("skipped", "Skipped"),
    ("failed", "Failed"),
]

SCAN_TYPE_CHOICES = [
    ("sast", "SAST"),
    ("dast", "DAST"),
    ("sca", "SCA"),
    ("secrets", "Secret Scanning"),
    ("iac", "IaC"),
    ("container", "Container"),
    ("api", "API Security"),
    ("full", "Full Scan"),
]

SEVERITY_CHOICES = [
    ("critical", "Critical"),
    ("high", "High"),
    ("medium", "Medium"),
    ("low", "Low"),
    ("info", "Info"),
]

CONFIDENCE_CHOICES = [
    ("very_high", "Very High"),
    ("high", "High"),
    ("medium", "Medium"),
    ("low", "Low"),
]

FINDING_STATUS_CHOICES = [
    ("open", "Open"),
    ("fixed", "Fixed"),
    ("accepted_risk", "Accepted Risk"),
    ("false_positive", "False Positive"),
    ("ignored", "Ignored"),
]

GIT_PROVIDER_CHOICES = [
    ("github", "GitHub"),
    ("gitlab", "GitLab"),
    ("bitbucket", "Bitbucket"),
    ("azure_devops", "Azure DevOps"),
]

GIT_AUTH_TYPE_CHOICES = [
    ("public", "Public"),
    ("personal_access_token", "Personal Access Token"),
    ("oauth", "OAuth"),
    ("github_app", "GitHub App"),
]

GIT_INTEGRATION_STATUS_CHOICES = [
    ("active", "Active"),
    ("expired", "Expired"),
    ("revoked", "Revoked"),
    ("error", "Error"),
]

VISIBILITY_CHOICES = [
    ("public", "Public"),
    ("private", "Private"),
    ("internal", "Internal"),
]

ACCESS_MODE_CHOICES = [
    ("public", "Public"),
    ("integration", "Integration"),
    ("github_app", "GitHub App"),
    ("local_path", "Local Path"),
]

LAST_ACCESS_STATUS_CHOICES = [
    ("accessible", "Accessible"),
    ("forbidden", "Forbidden"),
    ("not_found", "Not Found"),
    ("error", "Error"),
]

AUDIT_EVENT_CHOICES = [
    ("organization_created", "Organization Created"),
    ("project_created", "Project Created"),
    ("scan_started", "Scan Started"),
    ("scan_completed", "Scan Completed"),
    ("scan_failed", "Scan Failed"),
    ("finding_status_changed", "Finding Status Changed"),
    ("report_generated", "Report Generated"),
    ("git_integration_created", "Git Integration Created"),
    ("git_integration_updated", "Git Integration Updated"),
    ("git_integration_deleted", "Git Integration Deleted"),
    ("github_app_installation_created", "GitHub App Installation Created"),
    ("github_app_repository_synced", "GitHub App Repository Synced"),
    ("github_app_webhook_received", "GitHub App Webhook Received"),
    ("application_target_registered", "Application Target Registered"),
    ("application_target_challenge_created", "Application Target Challenge Created"),
    ("application_target_verified", "Application Target Verified"),
    ("testing_authorization_approved", "Testing Authorization Approved"),
    ("testing_authorization_revoked", "Testing Authorization Revoked"),
    ("token_used_for_scan", "Token Used for Scan"),
    ("token_failed", "Token Failed"),
    ("repository_added", "Repository Added"),
    ("scan_engine_started", "Scan Engine Started"),
    ("scan_engine_completed", "Scan Engine Completed"),
    ("finding_created", "Finding Created"),
    ("finding_ticket_created", "Finding Ticket Created"),
    ("finding_ticket_failed", "Finding Ticket Failed"),
    ("finding_pr_created", "Finding PR Created"),
    ("finding_pr_failed", "Finding PR Failed"),
    ("scan_policy_updated", "Scan Policy Updated"),
    ("scan_policy_deleted", "Scan Policy Deleted"),
    ("pentest_session_created", "Pentest Session Created"),
    ("pentest_session_completed", "Pentest Session Completed"),
    ("pentest_plan_generated", "Pentest Plan Generated"),
    ("pentest_proposal_approved", "Pentest Proposal Approved"),
    ("pentest_proposal_rejected", "Pentest Proposal Rejected"),
    ("pentest_execution_queued", "Pentest Execution Queued"),
    ("pentest_ai_planner_called", "Pentest AI Planner Called"),
]


# ---------------------------------------------------------------------------
# Organization & Membership
# ---------------------------------------------------------------------------


class SecureWiseOrganization(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=150)
    slug = models.SlugField(unique=True, max_length=100)
    description = models.TextField(blank=True)
    website = models.URLField(blank=True)
    logo_url = models.URLField(blank=True)
    is_active = models.BooleanField(default=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="owned_sw_orgs",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Organization"
        verbose_name_plural = "Organizations"
        ordering = ["-created_at"]

    def __str__(self):
        return self.name


class SecureWiseMembership(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(SecureWiseOrganization, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="sw_memberships")
    role = models.CharField(max_length=30, choices=ROLE_CHOICES, default="developer")
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sw_invitations_sent",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("organization", "user")
        verbose_name = "Membership"

    def __str__(self):
        return f"{self.user} @ {self.organization} ({self.role})"


# ---------------------------------------------------------------------------
# Git Integration
# ---------------------------------------------------------------------------


class SecureWiseGitHubAppState(models.Model):
    """Short-lived, single-use state for a GitHub App installation callback."""

    state_digest = models.CharField(max_length=64, primary_key=True)
    organization = models.ForeignKey(SecureWiseOrganization, on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class SecureWiseGitHubAppInstallation(models.Model):
    """Organization-scoped GitHub App installation; access tokens are never stored."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        SecureWiseOrganization, on_delete=models.CASCADE, related_name="github_app_installations"
    )
    installation_id = models.PositiveBigIntegerField(unique=True)
    account_id = models.PositiveBigIntegerField()
    account_login = models.CharField(max_length=200)
    account_type = models.CharField(max_length=30, blank=True)
    permissions = models.JSONField(default=dict, blank=True)
    suspended_at = models.DateTimeField(null=True, blank=True)
    removed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=("organization", "account_id"), name="sw_github_install_org_account_unique")
        ]


class SecureWiseGitHubWebhookDelivery(models.Model):
    """Replay ledger for signed GitHub App webhook deliveries; payloads are not retained."""

    delivery_id = models.CharField(max_length=200, primary_key=True)
    event_type = models.CharField(max_length=100)
    payload_sha256 = models.CharField(max_length=64)
    received_at = models.DateTimeField(auto_now_add=True)


class SecureWiseApplicationTarget(models.Model):
    """A customer application hostname with separately verified ownership."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        SecureWiseOrganization, on_delete=models.CASCADE, related_name="application_targets"
    )
    project = models.ForeignKey("SecureWiseProject", on_delete=models.CASCADE, related_name="application_targets")
    scheme = models.CharField(max_length=5, default="https")
    hostname = models.CharField(max_length=253)
    port = models.PositiveIntegerField(default=443)
    base_path = models.CharField(max_length=500, default="/")
    verified_at = models.DateTimeField(null=True, blank=True)
    ownership_revoked_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="sw_created_targets"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["hostname"]
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "hostname", "port"),
                name="sw_target_org_host_port_unique",
            )
        ]


class SecureWiseOwnershipChallenge(models.Model):
    METHOD_CHOICES = [("dns_txt", "DNS TXT"), ("https_well_known", "HTTPS well-known")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    target = models.ForeignKey(
        SecureWiseApplicationTarget, on_delete=models.CASCADE, related_name="ownership_challenges"
    )
    method = models.CharField(max_length=30, choices=METHOD_CHOICES)
    challenge_digest = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class SecureWiseTestingAuthorization(models.Model):
    ENVIRONMENT_CHOICES = [
        ("production", "Production"),
        ("staging", "Staging"),
        ("test", "Test"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        SecureWiseOrganization, on_delete=models.CASCADE, related_name="testing_authorizations"
    )
    target = models.ForeignKey(
        SecureWiseApplicationTarget, on_delete=models.CASCADE, related_name="testing_authorizations"
    )
    authorized_hosts = models.JSONField(default=list)
    allowed_ports = models.JSONField(default=list)
    allowed_paths = models.JSONField(default=list)
    excluded_paths = models.JSONField(default=list, blank=True)
    approved_scan_methods = models.JSONField(default=list)
    testing_environment = models.CharField(max_length=20, choices=ENVIRONMENT_CHOICES)
    starts_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="sw_testing_approvals"
    )
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class SecureWiseGitIntegration(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(SecureWiseOrganization, on_delete=models.CASCADE, related_name="git_integrations")
    provider = models.CharField(max_length=30, choices=GIT_PROVIDER_CHOICES)
    auth_type = models.CharField(max_length=30, choices=GIT_AUTH_TYPE_CHOICES, default="personal_access_token")
    name = models.CharField(max_length=150)
    base_url = models.URLField(default="https://github.com")
    # Token is stored encrypted; never returned in API responses
    _encrypted_access_token = models.BinaryField(null=True, blank=True, db_column="encrypted_access_token")
    token_last_four = models.CharField(max_length=4, blank=True)
    scopes = models.JSONField(default=list, blank=True)
    connected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="sw_git_integrations_connected",
    )
    connected_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=GIT_INTEGRATION_STATUS_CHOICES, default="active")
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Git Integration"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} ({self.provider})"

    def set_token(self, raw_token: str):
        """Encrypt and store token; save last four digits."""
        if not raw_token:
            return
        f = _get_fernet()
        self._encrypted_access_token = f.encrypt(raw_token.encode())
        self.token_last_four = raw_token[-4:] if len(raw_token) >= 4 else raw_token

    def get_token(self) -> str | None:
        """Decrypt and return token. Never log the result."""
        if not self._encrypted_access_token:
            return None
        f = _get_fernet()
        raw = bytes(self._encrypted_access_token)
        return f.decrypt(raw).decode()


# ---------------------------------------------------------------------------
# Project
# ---------------------------------------------------------------------------


class SecureWiseProject(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(SecureWiseOrganization, on_delete=models.CASCADE, related_name="projects")
    name = models.CharField(max_length=150)
    slug = models.SlugField(max_length=100)
    description = models.TextField(blank=True)
    tags = models.JSONField(default=list, blank=True)
    risk_level = models.CharField(
        max_length=20,
        choices=SEVERITY_CHOICES,
        default="medium",
        help_text="Overall risk classification for this project.",
    )
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="sw_created_projects",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("organization", "slug")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.organization.name} / {self.name}"


# ---------------------------------------------------------------------------
# Repository
# ---------------------------------------------------------------------------


class SecureWiseRepository(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(SecureWiseOrganization, on_delete=models.CASCADE, related_name="repositories")
    project = models.ForeignKey(
        SecureWiseProject,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="repositories",
    )
    integration = models.ForeignKey(
        SecureWiseGitIntegration,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="repositories",
        help_text="Git integration used for private repo access.",
    )
    github_app_installation = models.ForeignKey(
        SecureWiseGitHubAppInstallation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="repositories",
    )
    provider_repository_id = models.PositiveBigIntegerField(null=True, blank=True, db_index=True)
    name = models.CharField(max_length=200)
    provider = models.CharField(max_length=30, choices=GIT_PROVIDER_CHOICES, blank=True)
    repository_url = models.CharField(max_length=500, blank=True, validators=[URLValidator()])
    local_path = models.CharField(
        max_length=1000,
        blank=True,
        help_text="Server-local repository path used when access_mode='local_path'.",
    )
    clone_url = models.CharField(max_length=500, blank=True)
    default_branch = models.CharField(max_length=100, default="main")
    visibility = models.CharField(max_length=20, choices=VISIBILITY_CHOICES, default="public")
    access_mode = models.CharField(max_length=20, choices=ACCESS_MODE_CHOICES, default="public")
    last_access_check_at = models.DateTimeField(null=True, blank=True)
    last_access_status = models.CharField(max_length=20, choices=LAST_ACCESS_STATUS_CHOICES, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="sw_created_repositories",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "provider_repository_id"),
                condition=models.Q(provider_repository_id__isnull=False),
                name="sw_repo_org_provider_id_unique",
            )
        ]

    def __str__(self):
        return self.name


# ---------------------------------------------------------------------------
# Scan Policy
# ---------------------------------------------------------------------------


class SecureWiseScanPolicy(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(SecureWiseOrganization, on_delete=models.CASCADE, related_name="scan_policies")
    project = models.ForeignKey(
        SecureWiseProject,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="scan_policies",
    )
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    scan_types = models.JSONField(
        default=list,
        help_text="List of scan type keys, e.g. ['sast','sca']",
    )
    # Quality gate configuration
    fail_on_severity = models.CharField(max_length=20, choices=SEVERITY_CHOICES, default="high")
    max_critical = models.IntegerField(default=0)
    max_high = models.IntegerField(default=5)
    max_medium = models.IntegerField(default=-1, help_text="-1 = unlimited.")
    fail_on_secrets = models.BooleanField(default=True, help_text="Fail the gate if any open secret finding exists.")
    fail_on_new_findings_only = models.BooleanField(
        default=False,
        help_text="Only evaluate findings first discovered by this scan, ignoring pre-existing recurring issues.",
    )
    allow_accepted_risks = models.BooleanField(
        default=True, help_text="Findings marked 'Accepted Risk' don't count against the gate."
    )
    allow_false_positives = models.BooleanField(
        default=True, help_text="Findings marked 'False Positive' don't count against the gate."
    )
    is_default = models.BooleanField(
        default=False,
        help_text="Automatically applied to new scans in this organization when no policy is explicitly chosen.",
    )
    schedule_cron = models.CharField(max_length=100, blank=True, help_text="Cron expression for auto-scheduling.")
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="sw_created_policies",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Scan Policy"
        verbose_name_plural = "Scan Policies"

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.is_default:
            # Only one default policy per organization — demote any others.
            SecureWiseScanPolicy.objects.filter(organization=self.organization, is_default=True).exclude(
                pk=self.pk
            ).update(is_default=False)


class SecureWiseScanPolicyTemplate(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    key = models.SlugField(unique=True, max_length=80)
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    recommended_for = models.CharField(max_length=150, blank=True)
    scan_types = models.JSONField(default=list)
    fail_on_severity = models.CharField(max_length=20, choices=SEVERITY_CHOICES, default="high")
    max_critical = models.IntegerField(default=0)
    max_high = models.IntegerField(default=5)
    max_medium = models.IntegerField(default=-1, help_text="-1 = unlimited.")
    fail_on_secrets = models.BooleanField(default=True)
    fail_on_new_findings_only = models.BooleanField(default=False)
    allow_accepted_risks = models.BooleanField(default=True)
    allow_false_positives = models.BooleanField(default=True)
    is_recommended = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name = "Scan Policy Template"
        verbose_name_plural = "Scan Policy Templates"

    def __str__(self):
        return self.name


# ---------------------------------------------------------------------------
# Scan
# ---------------------------------------------------------------------------


class SecureWiseScan(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(SecureWiseOrganization, on_delete=models.CASCADE, related_name="scans")
    project = models.ForeignKey(SecureWiseProject, on_delete=models.CASCADE, related_name="scans")
    repository = models.ForeignKey(
        SecureWiseRepository,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="scans",
    )
    testing_authorization = models.ForeignKey(
        SecureWiseTestingAuthorization,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="scans",
    )
    policy = models.ForeignKey(
        SecureWiseScanPolicy,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="scans",
    )
    scan_type = models.CharField(max_length=20, choices=SCAN_TYPE_CHOICES, default="full")
    branch = models.CharField(max_length=200, blank=True)
    commit_sha = models.CharField(max_length=64, blank=True)
    status = models.CharField(max_length=30, choices=SCAN_STATUS_CHOICES, default="pending")
    worker_claimed_at = models.DateTimeField(null=True, blank=True)
    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="sw_triggered_scans",
    )
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    duration_seconds = models.IntegerField(null=True, blank=True)
    error_message = models.TextField(blank=True)
    scanner_metadata = models.JSONField(default=dict, blank=True)
    # Quality gate result
    quality_gate_passed = models.BooleanField(null=True, blank=True)
    bypass_quality_gate = models.BooleanField(
        default=False, help_text="User explicitly opted out of quality gate enforcement for this scan."
    )
    bypass_reason = models.TextField(blank=True, help_text="Why the quality gate was bypassed for this scan.")

    # A scan created via the "Retry" action points back at the scan it retried, for audit history.
    retry_of = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="retries",
    )

    progress = models.PositiveSmallIntegerField(default=0, help_text="Scan progress percentage (0-100).")
    selected_engines = models.JSONField(
        default=list, blank=True, help_text="Resolved list of engines this scan will run/ran, e.g. ['sast','sca']."
    )
    target_url = models.URLField(blank=True, help_text="Target URL for DAST scanning.")
    api_spec_url = models.CharField(
        max_length=500, blank=True, help_text="Path or URL to an OpenAPI/Swagger spec for API scanning."
    )
    docker_image = models.CharField(
        max_length=300, blank=True, help_text="Docker image reference for container scanning."
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Scan {self.id} [{self.scan_type}] - {self.status}"


class SecureWiseScanEngineResult(models.Model):
    """Per-engine result for a scan (e.g. sast/sca/secrets/dast/iac/container/api)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    scan = models.ForeignKey(SecureWiseScan, on_delete=models.CASCADE, related_name="engine_results")
    engine = models.CharField(max_length=20, choices=ENGINE_CHOICES)
    status = models.CharField(max_length=20, choices=ENGINE_STATUS_CHOICES, default="pending")
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    duration_seconds = models.IntegerField(null=True, blank=True)
    findings_count = models.IntegerField(default=0)
    skipped_reason = models.TextField(blank=True)
    raw_summary = models.JSONField(default=dict, blank=True, help_text="Tool used, files scanned, deps parsed, etc.")
    error_message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.engine} [{self.status}] for scan {self.scan_id}"


class SecureWiseWorkerRegistration(models.Model):
    worker_id = models.CharField(max_length=200, primary_key=True)
    capabilities = models.JSONField(default=list)
    metrics = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, default="online")
    last_seen_at = models.DateTimeField()
    active_job_id = models.CharField(max_length=64, blank=True)
    active_job_type = models.CharField(max_length=20, blank=True)
    active_job_started_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["worker_id"]


class SecureWiseExecutionLease(models.Model):
    """Database-backed global slot shared by every SecureWise queue consumer."""

    key = models.CharField(max_length=20, primary_key=True, default="global")
    job_id = models.CharField(max_length=64, blank=True)
    job_type = models.CharField(max_length=20, blank=True)
    worker_id = models.CharField(max_length=200, blank=True)
    fencing_token = models.CharField(max_length=64, blank=True)
    acquired_at = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    maintenance_mode = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(key="global"),
                name="sw_execution_lease_global_singleton",
            )
        ]


class SecureWiseWorkerLifecycle(models.Model):
    """Persistent control-plane state for the single EC2 worker."""

    key = models.CharField(max_length=20, primary_key=True, default="global")
    state = models.CharField(max_length=24, default="unknown")
    instance_id = models.CharField(max_length=32, blank=True)
    idle_since = models.DateTimeField(null=True, blank=True)
    transition_token = models.CharField(max_length=64, blank=True)
    deployment_token = models.CharField(max_length=64, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(key="global"),
                name="sw_worker_lifecycle_global_singleton",
            )
        ]


class SecureWiseWorkerProvisioningRequest(models.Model):
    """Durable singleton request to reconcile a missing assessment worker."""

    key = models.CharField(max_length=20, primary_key=True, default="global")
    request_id = models.UUIDField(default=uuid.uuid4, editable=False)
    state = models.CharField(max_length=20, default="pending")
    attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(key="global"),
                name="sw_worker_provisioning_global_singleton",
            )
        ]


class SecureWiseLifecycleOIDCUse(models.Model):
    """Single-use GitHub Actions identity token identifier."""

    digest = models.CharField(max_length=64, primary_key=True)
    expires_at = models.DateTimeField(db_index=True)


class SecureWiseLifecycleOperation(models.Model):
    """Persist the workflow owner and fence for a lifecycle operation."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=24)
    state = models.CharField(max_length=24)
    instance_id = models.CharField(max_length=32)
    workflow_run_id = models.CharField(max_length=32)
    workflow_run_attempt = models.CharField(max_length=16)
    fencing_token = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class SecureWiseAssessmentIdempotency(models.Model):
    """Records successful assessment submissions without storing their inputs."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    scope = models.CharField(max_length=255)
    key_digest = models.CharField(max_length=64)
    request_digest = models.CharField(max_length=64)
    resource_id = models.CharField(max_length=64, blank=True)
    response_status = models.PositiveSmallIntegerField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("user", "scope", "key_digest"), name="sw_assessment_idempotency_unique")
        ]


class SecureWiseAssessmentRuntime(models.Model):
    """Fenced process/runtime inventory used to prevent unsafe lease recovery."""

    STATUS_CHOICES = [
        ("starting", "Starting"),
        ("running", "Running"),
        ("completed", "Completed"),
        ("unknown", "Unknown"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    job_type = models.CharField(max_length=20)
    job_id = models.CharField(max_length=64)
    worker_id = models.CharField(max_length=200)
    execution_lease_id = models.CharField(max_length=20, default="global")
    fencing_token = models.CharField(max_length=64)
    runtime_type = models.CharField(max_length=32)
    runtime_name = models.CharField(max_length=120, blank=True)
    pid = models.PositiveIntegerField(null=True, blank=True)
    process_group_id = models.PositiveIntegerField(null=True, blank=True)
    process_start_ticks = models.BigIntegerField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="starting")
    started_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=("job_type", "job_id", "status"), name="sw_runtime_job_status_idx"),
            models.Index(fields=("worker_id", "status"), name="sw_runtime_worker_status_idx"),
        ]


PENTEST_SESSION_STATUS_CHOICES = [
    ("pending", "Pending"),
    ("queued", "Queued"),
    ("worker_claimed", "Worker Claimed"),
    ("running", "Running"),
    ("completed", "Completed"),
    ("completed_with_warnings", "Completed with Warnings"),
    ("failed", "Failed"),
    ("cancelled", "Cancelled"),
]

PENTEST_OUTCOME_CHOICES = [
    ("planned", "Planned"),
    ("confirmed_vulnerability", "Confirmed Vulnerability"),
    ("suspected_vulnerability", "Suspected Vulnerability"),
    ("inconclusive", "Inconclusive"),
    ("passed", "Passed"),
    ("not_executed", "Not Executed"),
]


class PentestSession(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(SecureWiseOrganization, on_delete=models.CASCADE, related_name="pentest_sessions")
    project = models.ForeignKey(SecureWiseProject, on_delete=models.CASCADE, related_name="pentest_sessions")
    repository = models.ForeignKey(SecureWiseRepository, on_delete=models.PROTECT, related_name="pentest_sessions")
    retest_of = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="retests")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="sw_pentest_sessions"
    )
    authorization_confirmed = models.BooleanField(default=False)
    authorization_reference = models.CharField(max_length=500)
    # Admin-confirmed opt-in to run on a worker below the recommended CPU/RAM (ACC fixture only).
    experimental_low_resource = models.BooleanField(default=False)
    mode = models.CharField(
        max_length=30,
        choices=[
            ("passive", "Passive"),
            ("authenticated_api", "Authenticated API"),
            ("authenticated_browser", "Authenticated Browser"),
            ("security_planning", "Security Test Planning"),
            ("approved_tests", "Approved Security Tests"),
        ],
        default="passive",
    )
    _encrypted_auth_config = models.BinaryField(null=True, blank=True, db_column="encrypted_auth_config")
    unified_scan = models.ForeignKey(
        SecureWiseScan,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="autopentest_sessions",
    )
    status = models.CharField(max_length=30, choices=PENTEST_SESSION_STATUS_CHOICES, default="pending")
    progress = models.PositiveSmallIntegerField(default=0)
    security_inventory = models.JSONField(default=dict, blank=True)
    worker_claimed_at = models.DateTimeField(null=True, blank=True)
    error_message = models.TextField(blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    timeout_seconds = models.PositiveSmallIntegerField(default=900)
    requests_per_minute = models.PositiveSmallIntegerField(default=30)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def set_auth_config(self, value: dict) -> None:
        import json

        self._encrypted_auth_config = _get_fernet().encrypt(json.dumps(value, separators=(",", ":")).encode())

    def get_auth_config(self) -> dict:
        import json

        if not self._encrypted_auth_config:
            return {}
        return json.loads(_get_fernet().decrypt(bytes(self._encrypted_auth_config)).decode())


class PentestScope(models.Model):
    session = models.ForeignKey(PentestSession, on_delete=models.CASCADE, related_name="scope")
    scheme = models.CharField(max_length=5, choices=[("http", "HTTP"), ("https", "HTTPS")])
    host = models.CharField(max_length=253)
    port = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("session", "scheme", "host", "port"), name="sw_pentest_scope_unique")
        ]


class PentestTestCase(models.Model):
    session = models.ForeignKey(PentestSession, on_delete=models.CASCADE, related_name="test_cases")
    test_key = models.CharField(max_length=200)
    title = models.CharField(max_length=300)
    category = models.CharField(max_length=50)
    endpoint = models.CharField(max_length=500, blank=True)
    method = models.CharField(max_length=10, blank=True)
    expected_behavior = models.TextField()
    status = models.CharField(max_length=30, choices=PENTEST_OUTCOME_CHOICES, default="planned")
    severity = models.CharField(max_length=20, choices=SEVERITY_CHOICES, default="info")
    confidence = models.CharField(max_length=20, choices=CONFIDENCE_CHOICES, default="low")
    cwe_id = models.CharField(max_length=20, blank=True)
    owasp_category = models.CharField(max_length=50, blank=True)
    recommendation = models.TextField(blank=True)
    source = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [models.UniqueConstraint(fields=("session", "test_key"), name="sw_pentest_test_case_unique")]


class PentestExecution(models.Model):
    test_case = models.ForeignKey(PentestTestCase, on_delete=models.CASCADE, related_name="executions")
    outcome = models.CharField(max_length=30, choices=PENTEST_OUTCOME_CHOICES, default="planned")
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    duration_ms = models.PositiveIntegerField(null=True, blank=True)
    summary = models.TextField(blank=True)
    error_message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class PentestEvidence(models.Model):
    execution = models.ForeignKey(PentestExecution, on_delete=models.CASCADE, related_name="evidence")
    kind = models.CharField(max_length=50)
    content = models.JSONField(default=dict)
    sha256 = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class PentestTestProposal(models.Model):
    APPROVAL_CHOICES = [
        ("pending", "Pending Review"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
        ("unsupported", "Not Executable"),
        ("executed", "Executed"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(PentestSession, on_delete=models.CASCADE, related_name="proposals")
    proposal_key = models.CharField(max_length=200)
    test_type = models.CharField(max_length=50)
    title = models.CharField(max_length=300)
    endpoint = models.CharField(max_length=500, blank=True)
    method = models.CharField(max_length=10, blank=True)
    required_role = models.CharField(max_length=100, blank=True)
    expected_property = models.TextField()
    safe_method = models.CharField(max_length=100)
    required_test_data = models.JSONField(default=dict, blank=True)
    estimated_cost = models.JSONField(default=dict, blank=True)
    parameter_schema = models.JSONField(default=dict, blank=True)
    safe_parameters = models.JSONField(default=dict, blank=True)
    cwe_id = models.CharField(max_length=20, blank=True)
    owasp_category = models.CharField(max_length=50, blank=True)
    severity = models.CharField(max_length=20, choices=SEVERITY_CHOICES, default="info")
    confidence = models.CharField(max_length=20, choices=CONFIDENCE_CHOICES, default="low")
    rationale = models.TextField()
    limitations = models.TextField(blank=True)
    execution_mode = models.CharField(max_length=30, blank=True)
    executable = models.BooleanField(default=False)
    approval_status = models.CharField(max_length=20, choices=APPROVAL_CHOICES, default="pending")
    source = models.CharField(max_length=20, default="deterministic")
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sw_approved_test_proposals",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    test_case = models.ForeignKey(
        PentestTestCase,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="proposal_links",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at", "proposal_key"]
        constraints = [models.UniqueConstraint(fields=("session", "proposal_key"), name="sw_pentest_proposal_unique")]


# ---------------------------------------------------------------------------
# Finding
# ---------------------------------------------------------------------------


class SecureWiseFinding(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # `scan` always points at the MOST RECENT scan that (re-)detected this issue, so
    # `GET /scans/{id}/findings/` reflects "everything this scan run currently sees".
    scan = models.ForeignKey(SecureWiseScan, on_delete=models.CASCADE, related_name="findings")
    # `first_seen_scan` never changes after creation — it's when this issue (by fingerprint)
    # was first discovered for this project. Used for "new vs recurring" reporting and for
    # policies with fail_on_new_findings_only.
    first_seen_scan = models.ForeignKey(
        SecureWiseScan,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="findings_first_seen",
    )
    last_seen_at = models.DateTimeField(null=True, blank=True, help_text="When this issue was last re-detected.")
    occurrence_count = models.PositiveIntegerField(
        default=1, help_text="Number of scans (across time) that have re-detected this issue."
    )
    project = models.ForeignKey(SecureWiseProject, on_delete=models.CASCADE, related_name="findings")
    organization = models.ForeignKey(SecureWiseOrganization, on_delete=models.CASCADE, related_name="findings")

    title = models.CharField(max_length=500)
    description = models.TextField(blank=True)
    file_path = models.CharField(max_length=500, blank=True)
    line_number = models.IntegerField(null=True, blank=True)
    endpoint = models.CharField(max_length=500, blank=True)
    cwe_id = models.CharField(max_length=20, blank=True, help_text="e.g. CWE-79")
    owasp_category = models.CharField(max_length=50, blank=True, help_text="e.g. A01:2021")

    scanner_type = models.CharField(max_length=20, choices=SCAN_TYPE_CHOICES, blank=True)
    severity = models.CharField(max_length=20, choices=SEVERITY_CHOICES, default="medium")
    confidence = models.CharField(max_length=20, choices=CONFIDENCE_CHOICES, default="medium")
    status = models.CharField(max_length=20, choices=FINDING_STATUS_CHOICES, default="open")

    risk = models.TextField(blank=True)
    impact = models.TextField(blank=True)
    recommendation = models.TextField(blank=True)
    bad_code_example = models.TextField(blank=True)
    fixed_code_example = models.TextField(blank=True)
    code_snippet = models.TextField(blank=True)
    ticket_url = models.URLField(max_length=500, blank=True)
    ticket_created_at = models.DateTimeField(null=True, blank=True)
    pr_url = models.URLField(max_length=500, blank=True)
    pr_created_at = models.DateTimeField(null=True, blank=True)
    evidence = models.JSONField(default=dict, blank=True)
    fingerprint = models.CharField(max_length=128, blank=True, db_index=True)

    # Populated on demand via services/ai_recommendation.py (POST /findings/{id}/ai-suggestion/).
    ai_fix_suggestion = models.TextField(
        blank=True,
        help_text="AI-generated fix recommendation (see services/ai_recommendation.py).",
    )

    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sw_reviewed_findings",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"[{self.severity.upper()}] {self.title}"

    @staticmethod
    def for_scan_q(scan_id):
        """
        Findings "belonging" to a scan run = anything first discovered in it OR
        still re-detected (last_seen) as of it. This lets a rescan of unchanged
        code keep showing pre-existing issues in the new scan's findings list,
        without creating duplicate rows for the same fingerprint.
        """
        from django.db.models import Q

        return Q(scan_id=scan_id) | Q(first_seen_scan_id=scan_id)


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


class SecureWiseReport(models.Model):
    REPORT_FORMAT_CHOICES = [
        ("json", "JSON"),
        ("html", "HTML"),
        ("pdf", "PDF"),
    ]
    REPORT_STATUS_CHOICES = [
        ("generating", "Generating"),
        ("ready", "Ready"),
        ("failed", "Failed"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(SecureWiseOrganization, on_delete=models.CASCADE, related_name="reports")
    project = models.ForeignKey(SecureWiseProject, on_delete=models.CASCADE, related_name="reports")
    scan = models.ForeignKey(
        SecureWiseScan,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reports",
    )
    title = models.CharField(max_length=200)
    format = models.CharField(max_length=10, choices=REPORT_FORMAT_CHOICES, default="json")
    status = models.CharField(max_length=20, choices=REPORT_STATUS_CHOICES, default="generating")
    # Stores the full JSON report payload
    report_data = models.JSONField(default=dict, blank=True)
    quality_gate_passed = models.BooleanField(null=True, blank=True)
    generated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="sw_generated_reports",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title


# ---------------------------------------------------------------------------
# Integration (external tools: Jira, Slack, etc.)
# ---------------------------------------------------------------------------


class SecureWiseIntegration(models.Model):
    INTEGRATION_TYPE_CHOICES = [
        ("jira", "Jira"),
        ("slack", "Slack"),
        ("github_issues", "GitHub Issues"),
        ("pagerduty", "PagerDuty"),
        ("webhook", "Webhook"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(SecureWiseOrganization, on_delete=models.CASCADE, related_name="integrations")
    integration_type = models.CharField(max_length=30, choices=INTEGRATION_TYPE_CHOICES)
    name = models.CharField(max_length=150)
    config = models.JSONField(default=dict, blank=True, help_text="Non-sensitive config values.")
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="sw_created_integrations",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} ({self.integration_type})"


# ---------------------------------------------------------------------------
# Audit Log
# ---------------------------------------------------------------------------


class SecureWiseAuditLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        SecureWiseOrganization,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_logs",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sw_audit_logs",
    )
    event = models.CharField(max_length=60, choices=AUDIT_EVENT_CHOICES)
    target_type = models.CharField(max_length=60, blank=True)
    target_id = models.CharField(max_length=64, blank=True)
    detail = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"[{self.event}] by {self.user} at {self.created_at}"
