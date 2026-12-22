"""
SecureWise scanner service — orchestrates cloning a repository and running
the resolved set of real/fallback scan engines via ScannerOrchestrator.

Security rules:
- Tokens are decrypted only inside this runtime, never logged.
- Clone directory is always deleted after scan.
- Authenticated clone URL is never stored or logged.
"""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path

from apps.securewise.runtime.logs import redact_secrets
from apps.securewise.scanners.mode_labels import engine_ran_in_real_tool_mode
from apps.securewise.scanners.orchestrator import ScannerOrchestrator
from apps.securewise.scanners.repository import clone_repository

logger = logging.getLogger(__name__)


class ScannerRunner:
    """
    Orchestrates cloning a repository and running one or more scan engines.
    """

    def run_scan(
        self,
        scan_id: str,
        worker_id: str = "",
        fencing_token: str = "",
        lease_lost=None,
    ) -> None:
        """Entry point called by the view after saving the scan."""
        from django.utils import timezone

        from apps.securewise.models import SecureWiseAuditLog, SecureWiseScan
        from apps.securewise.services.worker import ExecutionLeaseLost, assert_execution_lease

        def guard_lease():
            if lease_lost is not None and lease_lost.is_set():
                raise ExecutionLeaseLost("The assessment execution lease was lost.")
            if fencing_token:
                assert_execution_lease(worker_id, "scan", scan_id, fencing_token)

        guard_lease()
        try:
            scan = SecureWiseScan.objects.select_related(
                "repository", "repository__integration", "project", "organization", "policy"
            ).get(id=scan_id)
        except SecureWiseScan.DoesNotExist:
            logger.error("ScannerRunner: scan %s not found", scan_id)
            return

        if scan.status == "cancelled":
            return
        scan._securewise_lease_guard = guard_lease
        from .public_website import execute_public_check, is_public_check

        if is_public_check(scan):
            execute_public_check(scan, worker_id)
            return
        scan._securewise_worker_id = worker_id
        claimed_at = scan.worker_claimed_at
        guard_lease()
        scan.engine_results.all().delete()
        scan.status = "running"
        scan.started_at = timezone.now()
        scan.progress = 0
        # worker_claimed_at is cleared on completion, so keep a durable, non-secret execution record.
        scan.scanner_metadata = {
            **(scan.scanner_metadata or {}),
            "execution": {
                "worker_id": worker_id[:120],
                "claimed_at": claimed_at.isoformat() if claimed_at else None,
                "started_at": scan.started_at.isoformat(),
            },
        }
        guard_lease()
        scan.save(update_fields=["status", "started_at", "progress", "scanner_metadata"])
        logger.info("Scan %s claimed by worker %s and started", scan.id, worker_id or "unknown")

        # Use the stored FK: the isolated worker cannot SELECT the auth user table.
        guard_lease()
        SecureWiseAuditLog.objects.create(
            organization=scan.organization,
            user_id=scan.triggered_by_id,
            event="scan_started",
            target_type="SecureWiseScan",
            target_id=str(scan.id),
            detail={
                "scan_type": scan.scan_type,
                "project": str(scan.project_id),
                "worker_id": worker_id[:120],
                "claimed_at": claimed_at.isoformat() if claimed_at else None,
            },
        )

        all_findings = []
        engine_meta: dict = {}
        any_engine_failed = False
        any_engine_skipped = False
        error_msg = ""

        try:
            guard_lease()
            with tempfile.TemporaryDirectory(prefix="sw_scan_") as tmpdir:
                repo_path = Path(tmpdir) / "repo"

                if scan.repository:
                    scan.status = "cloning"
                    scan.save(update_fields=["status"])
                    clone_repository(scan, repo_path, allowed_root=Path(tmpdir))
                else:
                    repo_path.mkdir(parents=True, exist_ok=True)

                orchestrator = ScannerOrchestrator()
                all_findings, engine_meta, any_engine_failed, any_engine_skipped = orchestrator.run(scan, repo_path)
                scan.scanner_metadata = {**(scan.scanner_metadata or {}), **engine_meta}
            # tempdir is cleaned up here automatically

        except ExecutionLeaseLost:
            raise
        except Exception as exc:
            logger.exception("Scan %s failed during execution", scan_id)
            error_msg = redact_secrets(str(exc))[:4000]

        # Persist findings — deduplicated by (project, fingerprint) so rescans of
        # unchanged code update the existing issue instead of creating duplicates.
        guard_lease()
        new_count, recurring_count, reopened_count, new_finding_ids = self._persist_findings(scan, all_findings)

        if new_count:
            SecureWiseAuditLog.objects.create(
                organization=scan.organization,
                user_id=scan.triggered_by_id,
                event="finding_created",
                target_type="SecureWiseScan",
                target_id=str(scan.id),
                detail={"count": new_count},
            )
        if reopened_count:
            SecureWiseAuditLog.objects.create(
                organization=scan.organization,
                user_id=scan.triggered_by_id,
                event="finding_reopened",
                target_type="SecureWiseScan",
                target_id=str(scan.id),
                detail={"count": reopened_count},
            )

        # Auto-resolve: findings the just-ran engines used to detect but no longer do.
        auto_resolved_count = self._auto_resolve_findings(scan, engine_meta, all_findings)
        if auto_resolved_count:
            SecureWiseAuditLog.objects.create(
                organization=scan.organization,
                user_id=scan.triggered_by_id,
                event="finding_auto_resolved",
                target_type="SecureWiseScan",
                target_id=str(scan.id),
                detail={"count": auto_resolved_count},
            )

        # Quality gate — evaluated against the current persisted/deduplicated state.
        quality_gate_passed = self._evaluate_quality_gate(scan, new_finding_ids)

        completed_at = timezone.now()
        duration = int((completed_at - scan.started_at).total_seconds())

        scan.refresh_from_db(fields=["status"])
        if scan.status == "cancelled":
            final_status = "cancelled"
        elif error_msg:
            final_status = "failed"
        elif any_engine_failed:
            final_status = "completed_with_warnings"
        else:
            final_status = "completed"
            # Honesty check: never report a plain "Completed" if not a single
            # engine actually ran a real external security tool (i.e. every
            # engine that ran did so via a fallback heuristic, a passive-only
            # check, or was skipped entirely). See scanners/mode_labels.py and
            # docs/CURRENT_SECUREWISE_REVIEW.md — this prevents SecureWise from
            # silently implying full tool coverage when it did not happen.
            attempted_results = scan.engine_results.exclude(status__in=("pending", "running"))
            if attempted_results.exists() and not any(
                engine_ran_in_real_tool_mode(r.raw_summary) for r in attempted_results
            ):
                final_status = "completed_partial"
            elif any_engine_skipped:
                # Some engine (e.g. DAST auto-discovery could not safely start
                # the app) was skipped with a clear reason while other engines
                # ran real tools successfully — the scan is genuinely useful
                # but incomplete, so it must not be reported as a plain
                # "Completed". See docs/SMART_REPO_SCAN.md.
                final_status = "completed_with_warnings"

        scan.status = final_status
        scan.completed_at = completed_at
        scan.duration_seconds = duration
        scan.worker_claimed_at = None
        execution = dict((scan.scanner_metadata or {}).get("execution") or {})
        execution["completed_at"] = completed_at.isoformat() if completed_at else None
        scan.scanner_metadata = {**(scan.scanner_metadata or {}), "execution": execution}
        scan.error_message = error_msg
        scan.quality_gate_passed = quality_gate_passed
        scan.progress = 100 if final_status != "cancelled" else scan.progress
        guard_lease()
        scan.save(
            update_fields=[
                "status",
                "completed_at",
                "duration_seconds",
                "error_message",
                "worker_claimed_at",
                "quality_gate_passed",
                "scanner_metadata",
                "progress",
            ]
        )

        SecureWiseAuditLog.objects.create(
            organization=scan.organization,
            user_id=scan.triggered_by_id,
            event=(
                "scan_completed"
                if final_status in ("completed", "completed_with_warnings", "completed_partial")
                else "scan_failed"
            ),
            target_type="SecureWiseScan",
            target_id=str(scan.id),
            detail={
                "findings": len(all_findings),
                "quality_gate_passed": quality_gate_passed,
                "duration_seconds": duration,
                "status": final_status,
                "worker_id": execution.get("worker_id", ""),
            },
        )
        logger.info(
            "Scan %s finished with status %s on worker %s",
            scan.id,
            final_status,
            execution.get("worker_id") or "unknown",
        )

    # ------------------------------------------------------------------
    def _persist_findings(self, scan, findings: list) -> tuple[int, int, int, set]:
        """
        Merge normalized findings into SecureWiseFinding rows, deduplicated by
        (project, fingerprint). Rescanning the same repository re-detects the
        same issues — we must update the existing row (bump occurrence/last
        seen, reopen if it had been marked fixed) instead of inserting a
        duplicate. Findings without a fingerprint are always inserted as-is
        (can't be safely deduplicated).

        Returns (new_count, recurring_count, reopened_count, new_finding_ids).
        """
        from django.utils import timezone

        from apps.securewise.models import SecureWiseFinding

        now = timezone.now()
        new_count = 0
        recurring_count = 0
        reopened_count = 0
        new_finding_ids: set = set()

        fingerprints = [f.fingerprint for f in findings if f.fingerprint]
        # Re-query full objects only for the ones we need to update.
        existing_objs = {
            obj.fingerprint: obj
            for obj in SecureWiseFinding.objects.filter(project=scan.project, fingerprint__in=fingerprints)
        }

        to_create = []
        to_update = []
        for f in findings:
            existing = existing_objs.get(f.fingerprint) if f.fingerprint else None
            if existing:
                existing.scan = scan
                existing.last_seen_at = now
                existing.occurrence_count = (existing.occurrence_count or 1) + 1
                # Refresh descriptive fields in case code/content changed slightly.
                existing.severity = f.severity
                existing.confidence = f.confidence
                existing.description = f.description
                existing.evidence = f.evidence
                existing.code_snippet = f.code_snippet
                if existing.status == "fixed":
                    existing.status = "open"
                    existing.review_note = f"Automatically reopened: recurred in scan {scan.id}." + (
                        f" {existing.review_note}" if existing.review_note else ""
                    )
                    reopened_count += 1
                else:
                    recurring_count += 1
                to_update.append(existing)
            else:
                obj = SecureWiseFinding(
                    scan=scan,
                    first_seen_scan=scan,
                    last_seen_at=now,
                    occurrence_count=1,
                    project=scan.project,
                    organization=scan.organization,
                    title=f.title,
                    description=f.description,
                    severity=f.severity,
                    confidence=f.confidence,
                    scanner_type=f.scanner_type,
                    file_path=f.file_path,
                    line_number=f.line_number,
                    endpoint=f.endpoint,
                    cwe_id=f.cwe_id,
                    owasp_category=f.owasp_category,
                    risk=f.risk,
                    impact=f.impact,
                    recommendation=f.recommendation,
                    bad_code_example=f.bad_code_example,
                    fixed_code_example=f.fixed_code_example,
                    code_snippet=f.code_snippet,
                    evidence=f.evidence,
                    fingerprint=f.fingerprint,
                    status="open",
                )
                to_create.append(obj)
                new_count += 1

        if to_create:
            created = SecureWiseFinding.objects.bulk_create(to_create, ignore_conflicts=True)
            new_finding_ids.update(obj.id for obj in created)
        if to_update:
            SecureWiseFinding.objects.bulk_update(
                to_update,
                [
                    "scan",
                    "last_seen_at",
                    "occurrence_count",
                    "severity",
                    "confidence",
                    "description",
                    "evidence",
                    "code_snippet",
                    "status",
                    "review_note",
                ],
            )

        return new_count, recurring_count, reopened_count, new_finding_ids

    # ------------------------------------------------------------------
    def _auto_resolve_findings(self, scan, engine_meta: dict, findings: list) -> int:
        """
        For each engine that just ran successfully, any previously-open finding
        of that scanner_type that was NOT re-detected this run is considered
        fixed (the code/config no longer triggers it) and is auto-resolved —
        mirroring how SonarQube/Snyk/Semgrep handle disappearing issues on
        rescans. Only applies to engines that actually completed (skipped or
        failed engines give no signal either way, so we leave those findings
        alone).
        """
        from django.utils import timezone

        from apps.securewise.models import SecureWiseFinding

        detected_fingerprints = {f.fingerprint for f in findings if f.fingerprint}
        completed_engines = list(scan.engine_results.filter(status="completed").values_list("engine", flat=True))
        if not completed_engines:
            return 0

        stale_findings = list(
            SecureWiseFinding.objects.filter(
                project=scan.project,
                scanner_type__in=completed_engines,
                status="open",
            )
            .exclude(fingerprint="")
            .exclude(fingerprint__in=detected_fingerprints)
        )
        if not stale_findings:
            return 0

        now = timezone.now()
        for finding in stale_findings:
            finding.status = "fixed"
            finding.reviewed_at = now
            finding.review_note = f"Auto-resolved: not detected in scan {scan.id}."

        SecureWiseFinding.objects.bulk_update(stale_findings, ["status", "reviewed_at", "review_note"])
        return len(stale_findings)

    # ------------------------------------------------------------------
    def _evaluate_quality_gate(self, scan, new_finding_ids: set) -> bool | None:
        """
        Returns True/False if a quality gate policy was evaluated, or None if
        no policy is attached to this scan, or the user explicitly bypassed
        the gate for this run — either way "not applicable" must NOT be
        rendered as "passed" by callers/UI.

        Evaluates against the *current* persisted/deduplicated open findings
        for the project (not just this run's raw output), so a policy
        correctly reflects recurring unresolved issues too — unless the
        policy opts into fail_on_new_findings_only.
        """
        from apps.securewise.models import SecureWiseFinding

        if scan.bypass_quality_gate:
            return None
        policy = scan.policy
        if not policy:
            return None

        statuses = ["open"]
        if not policy.allow_accepted_risks:
            statuses.append("accepted_risk")
        if not policy.allow_false_positives:
            statuses.append("false_positive")

        qs = SecureWiseFinding.objects.filter(project=scan.project, status__in=statuses)
        if policy.fail_on_new_findings_only:
            qs = qs.filter(id__in=new_finding_ids)

        if policy.fail_on_secrets and qs.filter(scanner_type="secrets").exists():
            return False

        severity_order = ["critical", "high", "medium", "low", "info"]
        fail_idx = severity_order.index(policy.fail_on_severity)
        if qs.filter(severity__in=severity_order[: fail_idx + 1]).exists():
            return False

        critical_count = qs.filter(severity="critical").count()
        high_count = qs.filter(severity="high").count()
        medium_count = qs.filter(severity="medium").count()
        if critical_count > policy.max_critical:
            return False
        if high_count > policy.max_high:
            return False
        if policy.max_medium >= 0 and medium_count > policy.max_medium:
            return False
        return True
