# SecureWise MVP: repeatable EC2 session preflight

The MVP uses one budget-limited EC2 host, with separate security profiles and
only one assessment in progress at a time. This document and the host inventory
script are preparation and validation tools, not an unattended installer or
scheduler. The existing worker profiles, target authorization, database grants,
network policy and deployment enablement remain unchanged.

## Before the paid session

- Review the current main-branch revision, CI, existing AWS deployment settings,
  and approved spending window. Do not retry the old instance-ID deployment.
- Keep the existing worker deployment flag paused until the replacement host,
  reviewed SSM configuration and appropriate approval are in place.
- Reuse the repository's existing [Linux installer](../deploy/linux-worker/README.md)
  and [runtime deployment runbook](SECUREWISE_WORKER_RUNTIME_DEPLOYMENT.md)
  instead of maintaining manual one-off edits on a disposable instance.
- Keep the original account, database TLS trust, limited worker role, secrets
  injection and one-hour termination policy. An EC2 Spot cap or local poweroff
  schedule alone does not establish a monthly AWS spending cap.

## Read-only host inventory

From the reviewed checkout on an already approved host:

```sh
python3 scripts/check_securewise_mvp_host.py
```

If an independently configured rootless daemon exists, the operator can supply
its existing local socket explicitly. Do not pass any credentials to this
script. It will not try the rootful socket or discover or change credentials.

The JSON output is a fixed set of booleans. A nonzero exit means at least one
host prerequisite was not observed. It checks the local poweroff schedule,
existing website-worker/egress service state, the age and matching ruleset
digest of an existing egress proof, and (if explicitly selected) the
rootless daemon and existing pinned runtime images. The website service checks
use the AWS deployment unit names; other service layouts require separate
review. The inventory never refreshes proof, starts services, pulls images,
changes firewall policy, connects to a database, launches cloud resources,
claims a job, or sets GUI readiness. A matching existing proof is **not**
independent verification of network isolation.

Even if every observation is true, the result expressly does not establish
assessment execution, database isolation, credential parity, a spending cap,
or readiness. Continue with the existing independent operator checks.

## Acceptance checks

| Capability | Required evidence before claiming success |
| --- | --- |
| Host/session | Approved revision, verified duration and EC2 shutdown behavior, reviewed spending guard |
| Website | Independently reviewed egress policy; fresh proof; ownership and scope verified through application flow; single passive HTTPS check on the owner's domain |
| API | Rootless runtime isolation independently verified; controlled local fixture with synthetic users; no external production traffic |
| Browser | Pinned Playwright image; controlled local fixture and fixed non-destructive journey; no external production traffic |
| Database and credential isolation | TLS, limited worker role and credential parity checked using approved existing health checks; secrets never printed |
| GUI | Backend-derived worker status and observed execution coverage, with unverified prerequisites still shown as unavailable |

Record the revision, sanitized outcome, timestamps, blockers and rollback status
for each acceptance check. Do not represent an unavailable, skipped, or
partially completed check as passed. Do not start a new assessment when another
job is active or when the approved session lacks time to finish; stop and
preserve the existing termination schedule.

This PR does not install or activate any assessment engine, deploy cloud
infrastructure, enable target execution, modify production configuration, or
establish sequential scheduling. These require separate review and actual
execution evidence. Defer unrelated reporting and recovery changes.
