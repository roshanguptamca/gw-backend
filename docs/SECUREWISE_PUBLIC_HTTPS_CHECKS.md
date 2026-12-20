# Public HTTPS security checks (opt-in)

This is a non-invasive public metadata lookup, not penetration testing. An authenticated organization user with scan-write permission can submit an HTTPS origin without DNS ownership verification. Only DNS hostnames and port 443 at "/" are supported. The worker makes one HEAD request, validates the HTTPS certificate, records HTTP status and selected header presence, and does not follow redirects, download bodies, send credentials, generate findings, or run active scanners. Missing headers are not proof of vulnerability.

## Rollout

1. Merge and deploy the backend, but leave `SECUREWISE_PUBLIC_HTTPS_CHECKS_ENABLED` unset (disabled by default).
2. Update the existing dedicated `website_passive` worker image to the same commit, and confirm the real root-owned host egress proof is fresh. Enable the flag on that worker. The worker must advertise `public_https_metadata`, `dast` and `url_egress_restricted`. Do not enable this on a standard or lightweight worker.
3. Enable the same flag on the API. PostgreSQL transaction locking enforces database-wide quotas: 20 submissions/hour, three per organization and user/hour, one per exact hostname every five minutes and at most ten queued/running public checks. No generic retry or restart; stale claims fail without replay.
4. Merge/deploy the frontend. On Application Targets, choose a project and submit your public HTTPS origin. Confirm that the result says limited coverage and no finding or quality gate is changed.
5. On rollback, disable the API flag then the worker flag; cancel any queued public checks through the existing scan cancel API.

No existing target authorization, authenticated API/browser assessment, runtime build, credential encryption or ZAP policy is changed. Credential-bearing testing remains restricted to approved isolated targets. A public-only check never substitutes for an authorized assessment.

The feature must pass backend/worker integration and frontend tests plus an ACC smoke test before production enablement. If public usage grows, review quota/index performance and monitoring before increasing limits.
