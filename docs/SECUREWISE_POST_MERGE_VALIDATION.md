# SecureWise post-merge validation and rollback

This runbook is for the owner/operator after reviewing and merging the existing
pull requests. It is a validation plan, not evidence that production features
have been deployed or verified. Use only a controlled application and synthetic
accounts that the organization owns or is explicitly authorized to assess.

## Merge order

The backend and frontend changes are separate, non-stacked branches:

1. Merge backend PR #92 and backend PR #93. They are independent of each other.
2. Merge SecureWise frontend PR #13 after #92, then #14 after #93.
3. Separately, merge Kids frontend PR #17 before #18; #18 is based on #17.

PR #92 gates authenticated API worker capability advertisement on runtime
prerequisites. PR #93 adds consolidated AutoPentest session results. PR #13
consumes the backend readiness response, and PR #14 consumes the consolidated
report response.

These PRs add no database migrations. Do not apply a migration solely for these
changes.

## Deployment and validation checklist

Record the merged commit SHA, CI run URLs, deployment run URLs, UTC timestamps,
and sanitized result identifiers. Never copy credentials, cookies, raw
evidence, or sensitive response bodies into CI output or this record.

1. **Backend and frontend deployment**
   - Confirm backend CI passed for the merged `main` commit.
   - Confirm the Render backend reports healthy and serves authenticated
     SecureWise API requests.
   - Confirm the SecureWise Vercel production deployment completed for the
     expected frontend commit and the dashboard loads.
   - Confirm the Kids frontend only if validating PRs #17/#18; its Vercel
     account-verification check has previously blocked preview deployment.

2. **Automatic worker rebuild and restart**
   - Confirm the successful backend `main` push triggered the
     `SecureWise worker deployment` workflow.
   - Confirm the SSM deployment command for the configured worker instance
     completed with `Success`; a passed backend CI run alone is not proof of
     worker deployment.
   - If the workflow was not triggered, stop here and have the owner/operator
     investigate the workflow-run event and deployment permissions before
     manually dispatching it.

3. **Worker revision, registration, and heartbeat**
   - Verify the running worker image/process corresponds to the merged
     backend revision using the existing host deployment procedure.
   - In the authenticated worker-status response, verify a fresh heartbeat,
     expected worker profile, active-job state, and only the capabilities
     supported by the installed runtime.
   - Do not treat a configured environment variable or an old registration as
     proof that a capability is usable.

4. **Database connectivity and isolation**
   - Verify the worker establishes TLS connectivity to the configured Aiven
     PostgreSQL database and can claim, update, and release an authorized test
     job.
   - Verify the restricted worker database role remains in effect and cannot
     read Django authentication tables. Do not broaden grants to make a failed
     check pass.
   - Confirm the test job and report remain scoped to the expected organization
     and project.

5. **Public HTTPS metadata assessment**
   - Use an owned public HTTPS hostname and enable the public-check feature
     only after the dedicated website worker advertises its required
     capabilities and fresh egress proof.
   - Confirm the one-request HEAD-only behavior, validated TLS, selected header
     presence, no followed redirect, no response body, no credentials, and no
     generated finding or quality-gate change.
   - Disable the feature again if the worker or egress prerequisites are not
     satisfied.

6. **Authorized website assessment**
   - Use a target registered to the correct organization with a current,
     unrevoked authorization and explicit host/path scope.
   - Verify an expired, revoked, out-of-scope, or cross-organization target is
     rejected before execution.
   - If the deployed worker reports that the requested external-target
     assessment is unsupported, record it as unavailable; do not bypass its
     egress or scope controls.
   - Run only the policy and request volume approved for the controlled target.
     Verify the recorded status and sanitized evidence; do not expand to
     redirects, third-party hosts, or unspecified paths.

7. **Authenticated API assessment**
   - Use the controlled local fixture or an equivalent owned test application
     with synthetic identities and a reviewed, allowlisted repository digest.
   - Verify the worker reports the actual required runtime capabilities before
     queueing. Confirm the request set is limited to the configured safe,
     read-only scope and bounded rate/time limits.
   - Confirm evidence and findings persist, state-changing methods are not
     sent, cross-user checks use only synthetic identities, and credentials
     are absent from API responses, logs, audit details, and reports.

8. **Browser assessment**
   - Use the same controlled application and synthetic accounts. Confirm the
     pinned Playwright image is installed and the worker only advertises
     browser support when the runtime is present.
   - Verify a per-assessment isolated context, approved relative journeys,
     redirect/egress restrictions, timeouts, cancellation, sanitized evidence,
     and browser/container cleanup.
   - Do not use production customer credentials or enable arbitrary external
     browser navigation.

9. **One-click full assessment**
   - First confirm that a unified full-assessment submission endpoint and
     frontend action are present in the merged revision. The currently listed
     PRs #92, #93, #13, and #14 do not add a full-assessment orchestrator.
   - Until a separately reviewed implementation is merged, record this item
     as **not available**; do not simulate success by combining manual scans or
     marking readiness green.
   - Once available, use only a controlled project and verify parent/child
     execution identifiers, idempotent submission, per-engine status,
     cancellation, partial failure reporting, and accurate final status.

10. **Consolidated findings and report**
    - For a completed controlled AutoPentest session, retrieve its existing
      report endpoint and verify linked scan status, engine outcomes, deduped
      finding summaries, and test-case outcomes.
    - Verify organization/project association checks and that raw evidence,
      authentication material, and unsanitized engine output are not included
      in the consolidated payload.
    - Confirm the dashboard summary agrees with the backend report and that
      report download remains available.

11. **Interrupted-job recovery**
    - Use a controlled non-customer test job and worker. Interrupt the worker
      using the existing operator procedure, then verify the lease/heartbeat
      behavior, final status, and that stale attempts cannot overwrite newer
      results.
    - Confirm cancellation remains terminal and that retry does not execute
      after authorization expires or is revoked.
    - Record the observed retry/recovery behavior. Do not claim bounded retry
      support unless the deployed implementation and attempt limits are
      directly verified.

12. **Frontend readiness**
    - Query the authenticated
      `/securewise/scans/worker-status/` endpoint and confirm the dashboard
      reflects its returned capability blockers and worker state.
    - Check ready, configuration-required, authorization-required,
      worker-offline, degraded, and unavailable states by using controlled
      configuration/worker conditions; never by hardcoding or editing a
      successful response.

13. **Regression and final evidence**
    - Confirm the existing GitHub Actions checks passed for all merged PRs.
    - Re-run the existing backend and frontend regression suites appropriate
      to the release. Run Docker-backed fixture tests on the designated worker
      host where available; label mocked/unit results separately from actual
      runtime execution.
    - Recheck existing static scans, findings, report rendering, organization
      isolation, and worker database restrictions.

## Rollback

The checked-in worker deployment workflow waits for the SSM deployment command
to finish, but does not define an automated rollback to a prior worker image.
Do not assume that a failed deployment or health check restores the previous
revision.

1. Stop submitting new assessments and disable any newly enabled optional
   capability flags. Cancel queued test assessments through the existing
   authenticated API where appropriate.
2. If the worker is unhealthy, use the owner/operator's existing AWS SSM and
   host-service runbook to restore the last known-good worker revision. Confirm
   its image/revision, registration, heartbeat, and database restrictions
   before resuming the queue. If the existing deployment procedure cannot pin
   or restore a known-good revision, keep the worker stopped and escalate to
   the AWS operator; do not improvise instance or IAM changes.
3. Revert the affected merged PR using a reviewed revert PR; do not rewrite
   `main` history. Confirm backend CI passes and the worker deployment workflow
   completes for the reverted `main` revision.
4. Roll back the frontend independently by reverting its PR and confirming the
   prior Vercel production deployment is serving traffic.
5. For public HTTPS metadata checks, disable the API and dedicated-worker
   feature flags, then cancel any queued checks. Keep the capability disabled
   until the worker/egress prerequisites are restored.
6. Preserve sanitized deployment logs and job identifiers for diagnosis. Do
   not include credentials, cookies, raw evidence, or target secrets in the
   incident record.
