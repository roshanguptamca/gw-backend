# SecureWise API and browser worker runtime

This deployment integration reuses the existing authenticated API request
runner and pinned Playwright runner. It does not create workers or cloud
resources. API/browser capabilities remain unavailable until runtime
configuration, rootless Docker, image presence, and trusted runtime content
are verified by the worker.

## Protected worker environment

Keep the existing worker database connection, TLS configuration, and
organization isolation unchanged. Store values in the existing protected
worker environment file; never add secrets to Git, workflow output, container
arguments, or assessment evidence.

For the dedicated authenticated API profile, configure:

```text
SECUREWISE_WORKER_PROFILE=autopentest_api
SECUREWISE_AUTOPENTEST_REPOSITORY_ID=<approved repository UUID>
SECUREWISE_RUNTIME_BUILDS_ENABLED=true
SECUREWISE_TRUSTED_RUNTIME_CONTENT=<repository UUID>=<reviewed tree SHA-256>
SECUREWISE_ENCRYPTION_KEY=<same effective key configured for the backend>
DOCKER_HOST=unix:///run/user/<securewise-worker UID>/docker.sock
SECUREWISE_RUNNER_TYPE=linux_worker
SECUREWISE_RUNNER_PROVIDER=aws
SECUREWISE_WORKER_REVISION=<full deployed Git commit SHA>
```

The repository UUID must match the reviewed digest entry. The existing
`python:3.11-slim` API request-runner image is pulled only when this profile is
configured and a reachable rootless Docker daemon is present. The worker does
not advertise authenticated API capability unless the image is then confirmed
locally, the worker architecture is supported, resource limits pass, and the
backend/worker encryption-key fingerprints match.

For a standard worker that is explicitly approved for browser assessments,
configure:

```text
SECUREWISE_BROWSER_TESTING_ENABLED=true
SECUREWISE_RUNTIME_BUILDS_ENABLED=true
SECUREWISE_TRUSTED_RUNTIME_CONTENT=<approved repository UUID>=<reviewed tree SHA-256>
DOCKER_HOST=unix:///run/user/<securewise-worker UID>/docker.sock
SECUREWISE_RUNNER_TYPE=linux_worker
SECUREWISE_RUNNER_PROVIDER=aws
SECUREWISE_WORKER_REVISION=<full deployed Git commit SHA>
```

The Playwright image is built from the existing pinned
`Dockerfile.securewise-playwright` only when these settings are valid and the
image is missing. The build context contains only that Dockerfile and
`apps/securewise/browser/runner.cjs`; local environment files and unrelated
repository contents are excluded. The build still requires access to the
Docker base-image registry and npm package source already referenced by that
Dockerfile. Keep host egress restricted to the approved database, source,
image/package registries, DNS/NTP, and control-plane endpoints. Do not enable
the browser flag on shared or rootful Docker hosts.

`SECUREWISE_WORKER_REVISION` must be the full 40-character commit SHA when the
deployment is an archive without `.git`. A Git checkout may resolve the SHA
itself. The worker reports `unknown` rather than claiming a revision it cannot
verify.

## Startup and health verification

The tracked systemd units run runtime-image preparation and a database
registration/heartbeat probe in `ExecStartPre` before starting the worker.
The connectivity probe never claims a job and reuses a stable offline
registration for the host/profile. The worker exits with a
non-zero status if an explicitly configured runtime cannot be prepared; the
existing systemd `Restart=on-failure` policy then applies.

Run these commands as the worker service account with the same protected
environment as the service:

```sh
python manage.py securewise_worker --prepare-runtime-images --check-connectivity
python manage.py securewise_worker --verify-running --expected-revision <full-commit-sha>
```

The first command verifies image preparation plus database registration and
heartbeat without claiming work. The second requires a fresh online worker
registration for the host, a successful database `SELECT 1`, and the expected
commit revision. Its `SECUREWISE_WORKER_HEALTH=` JSON output contains only
sanitized revision, capability, image, isolation, database, and heartbeat
status; it does not include worker IDs, hostnames, key fingerprints, or secret
values. The authenticated worker-status API also reports aggregate runtime
image availability and worker revisions without exposing host identifiers.

## Existing AWS SSM deployment boundary

`.github/workflows/securewise-worker-deployment.yml` invokes the existing
`SecureWiseDeployWorkers` SSM document without parameters. The document source
is external to this repository and was not available for review. Therefore,
this repository change does not guess its parameters or modify its content.
The workflow now fails closed unless the SSM command returns exactly one
sanitized health report proving the deployed revision, fresh worker heartbeat,
database connectivity and restricted `auth_user` table privileges, and
consistency between advertised API/browser capabilities and the required
rootless images. The current external document must be updated to invoke the
post-start verification command below before that workflow check can pass.

Before claiming end-to-end deployment verification, update the reviewed SSM
document to install the tracked systemd unit and run
`manage.py securewise_worker --verify-running --expected-revision <revision>`
after restart, then make the workflow require the sanitized health report.
First inspect the document and its parameter contract with approved read-only
AWS access:

```sh
aws ssm describe-document --name SecureWiseDeployWorkers --region eu-central-1 --query 'Document.Parameters' --output json
aws ssm get-document --name SecureWiseDeployWorkers --document-format YAML --region eu-central-1 --query Content --output text
aws ssm list-document-versions --name SecureWiseDeployWorkers --region eu-central-1 --output table
```

No broader IAM permissions are required by the worker code in this change.
Do not replace the SSM document or change its IAM policy without review. The
worker code checks that the PostgreSQL worker role has no table privileges on
`auth_user`; it does not inspect or disclose other database grants.

## Recovery and retry policy

The existing 30-minute lease still recovers jobs left in `worker_claimed`
before execution. A job that was already running when its lease expires is
marked failed instead of being automatically replayed. A user must explicitly
retry it through the existing authorization-checked API, and retry is blocked
while a worker still reports a fresh active lease for that job. Database
connection errors use bounded reconnect backoff in the worker control loop;
they do not automatically re-run an assessment that entered execution.

For rollback, disable the browser/API flags and trusted digest entries, restore
the previously reviewed worker revision, then verify the matching revision
and heartbeat. Do not rotate the shared encryption key, alter worker database
grants, or delete assessment records. Remove only runtime images/resources
verified to belong to SecureWise after confirming that no active job uses
them.

## Validation boundary

Unit tests exercise configuration gating, sanitized health reports, rootless
image preparation, isolated Playwright build context, stale-job behavior, and
bounded database reconnects. They do not prove that AWS workers, the external
SSM document, the production database, or live assessments are operational.
