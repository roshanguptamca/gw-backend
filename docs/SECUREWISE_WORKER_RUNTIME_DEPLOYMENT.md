# SecureWise API and browser worker runtime

## Deployment safety status

The GitHub workflow discovers instances in `eu-central-1` using all
three tags: `Project=SecureWise`, `Environment=production`, and
`Name=securewise-prod-worker-01`. Multiple matching instances fail closed.
Automatic and manual deployments defer when no running instance is found;
manual provisioning and starting stopped instances are not yet implemented.

**Lifecycle limitation:** the owner reports that EventBridge
Scheduler in the `securewise-workers` group currently calls EC2
`TerminateInstances` directly approximately 55 minutes after launch using
`SecureWiseWorkerAutoTermination`. That bypasses queue draining and can
interrupt an assessment or deployment. The existing-worker workflow does not
change or verify that schedule and explicitly warns about this risk. A local
timer cannot prevent an independent schedule from terminating an active instance.

In the separate lifecycle phase, replace the direct termination target with an
enforced, reviewed termination flow that drains the queue, verifies the
execution lease and all assessment runtimes, and only then terminates.
Disable or replace existing direct termination schedules as part of the same
controlled change; do not rely on heartbeat expiry. A timeout, unreachable
database, unverified runtime, or failed drain must leave the instance running
and alert an administrator. This means the one-hour cost target cannot be
guaranteed when an assessment cannot finish safely. Unexpected Spot
interruptions must retain the existing fail-closed lease recovery.

The owner supplied the settings for launch template
`securewise-prod-worker-draft` version 5 and reports that its worker
bootstrap has not been validated. It does not set the
`SecureWiseAutoTerminate=true` tag required by the existing termination
role. Validate the bootstrap, pin the approved version, supply the required
tag, and verify that a newly launched host cannot consume jobs before its
safe termination schedule exists. The owner reports no currently active
termination schedules. No approved termination integration is implemented
in this phase. Do not launch instances to test it.

`scripts/validate_securewise_launch_template.py` can inspect pinned version 5
without launching an instance. It requires `ec2:DescribeLaunchTemplateVersions`
and `SECUREWISE_APPROVED_BOOTSTRAP_SHA256`, the lowercase SHA-256 of bootstrap
content independently reviewed and approved by the operator. It checks the
reported instance, network, storage, Spot, metadata and tag configuration, and
does not print user data. The digest is not yet configured or approved, and
this standalone check is not yet connected to a provisioning workflow.
The incremental read-only permission is specified in
`deploy/aws/iam/SecureWiseLifecycleTemplateRead.proposed.json`. It does not
grant launching, termination, scheduling, or role passing and is not a
complete Phase 2 IAM policy.

The draft `worker_ec2_inventory` service checks the AWS account, region,
worker tags, launch-template ID and known versions 4 or 5, all inventory pages
and an explicitly recorded instance ID. Recognizing version 5 here does not
approve its bootstrap for provisioning.
An absent instance or an AWS not-found error is not treated as proof of
termination. Reconciliation can cordon claims when a known instance is
shutting down and record a verified termination without releasing an
assessment lease; it leaves maintenance mode enabled. When no live instance is
discovered, the workflow queries this state and reconciles a recorded shutdown
using EC2 inventory. It still cannot provision, schedule or terminate a worker.

The draft exposes `POST /api/securewise/internal/worker-lifecycle/` for the
production deployment workflow. It accepts a GitHub Actions OIDC token with
audience `https://api.guidewisey.com/securewise-worker-lifecycle`, issued for
repository ID `1150020639`, the `securewise-worker-deployment.yml` workflow
on `refs/heads/main`, and the `Production` environment. Each token is
single-use; a fresh token is required for every request. Deployment operations
also require their original run ID, attempt and returned fencing token.
Responses contain fencing tokens and must not be logged. The API supports
status, deployment fencing, and read-only termination reconciliation; it does
not authorize provisioning or termination. The missing-worker workflow uses
status and reconciliation, but does not yet acquire the deployment fence.
It requires migration `0025_securewiselifecycleapi` before use.

For reconciliation, the same GitHub job must supply a second fresh OIDC token
with audience `sts.amazonaws.com`; both tokens must carry the same `run_id`,
`run_attempt`, and nonempty `check_run_id`. The backend exchanges it with
regional STS for the existing `SecureWiseGitHubDeployment` role and applies an
inline session policy allowing only `ec2:DescribeInstances` in `eu-central-1`.
It verifies account, role session and instance identity before using EC2 data.
Render needs outbound HTTPS access to GitHub's OIDC JWKS, regional STS and EC2
endpoints. Do not log either OIDC token or the
`X-SecureWise-AWS-OIDC-Token` header. The role trust policy must allow the
production environment subject and `sts.amazonaws.com` audience; the role's
effective permissions must allow `ec2:DescribeInstances`. If GitHub does not
issue `check_run_id`, reconciliation fails closed.

Before applying the remaining lifecycle infrastructure, inspect these exact
AWS resources without exposing credentials:

- IAM `GetRole` for `SecureWiseGitHubDeployment`: inspect
  `AssumeRolePolicyDocument` and `MaxSessionDuration`; use
  `ListRolePolicies`/`GetRolePolicy` and
  `ListAttachedRolePolicies`/`GetPolicyVersion` to verify its effective EC2 and
  SSM permissions and any permissions boundary.
- EC2 `DescribeLaunchTemplateVersions` for
  `lt-084263eca0ebfea92`, version `5`: independently review the decoded
  `LaunchTemplateData.UserData`, its SHA-256, and whether startup prevents
  worker claims until fencing and readiness checks succeed. Do not copy
  bootstrap secrets into tickets, logs or source control.
- SSM `DescribeDocument` and `GetDocument` for `SecureWiseDeployWorkers`:
  inspect the active numeric version, hash and content before modifying its
  deployment-lock coordination.
- EventBridge Scheduler `ListSchedules` in group `securewise-workers`, followed
  by `GetSchedule` for each matching schedule: inspect `State`,
  `ScheduleExpression`, `FlexibleTimeWindow`, `Target.Arn`, `Target.RoleArn`
  and `Target.Input` so direct EC2 termination can be replaced safely.

The deployment role requires `ec2:DescribeInstances`,
`ec2:DescribeInstanceStatus`, and `ssm:DescribeInstanceInformation` for
discovery and readiness, in addition to its existing SSM and STS permissions.
The owner reports that `ssm:SendCommand` currently names an obsolete
instance; replace that instance restriction with reviewed restrictions for
the deployment document and the three worker tags. A proposed replacement
for the reported deployment role inline policy is available at
`deploy/aws/iam/SecureWiseRestrictedDeployment.proposed.json`. It covers only
discovery and the existing deployment document, not provisioning, stopping,
starting, scheduling, or termination. It has not been applied or tested
against the production IAM role; review it and verify authorization before
use. Provisioning, scheduling, and role-passing permissions and their
resource/tag conditions cannot be determined safely until the launch
template's worker bootstrap and termination flow are reviewed.

The version-controlled SSM document uses quiet Docker builds to reduce the
chance that build progress displaces the health report in the bounded SSM
command output. Review and promote that document version before relying on this
workflow; changing the GitHub workflow does not update the AWS SSM document.

### Dedicated provisioning GitHub App

The Phase 2 provisioning integration is incomplete and is not connected to
worker startup. Queued submissions persist a deduplicated reconciliation
request, but nothing consumes it yet. The restricted dispatch helper does not
itself provision an instance or reconcile uncertain dispatches.

For the future event-driven integration, create a separate GitHub App and
install it on **only** `roshanguptamca/gw-backend`. Grant repository
**Actions: read and write** and **Metadata: read** only; do not broaden the
existing read-only repository-scanning app. Disable the webhook if unused.
Generate a private key and store the following only as protected Render
backend environment variables:

```text
SECUREWISE_PROVISIONER_GITHUB_APP_ID
SECUREWISE_PROVISIONER_GITHUB_INSTALLATION_ID
SECUREWISE_PROVISIONER_GITHUB_PRIVATE_KEY
```

The helper requests a short-lived installation token restricted to
`gw-backend` and dispatches only `securewise-worker-deployment.yml` on
`main`. AWS authentication remains the existing GitHub Actions OIDC role.
Do not enable provisioning until the persistent deduplication, termination
reconciliation, idle scheduler and workflow provisioning paths are complete
and tested. A network timeout or server error after dispatch is an uncertain
outcome; do not retry it without reconciling the previous workflow.

When that integration is implemented, a new submission during idle draining
must cancel shutdown. Once termination is committed, submissions must receive
HTTP 503 with `Retry-After: 30` until termination is confirmed. Clients must
retry with the same idempotency key, preserving the submitted configuration;
an uncertain EC2 termination must not permit replacement provisioning.

The draft frontend retry sends `Idempotency-Key` on assessment submissions.
Before rollout, an authorized administrator must verify that the backend CORS
policy permits that request header and exposes `Retry-After`. The retry uses
30 seconds when the response header is not exposed. Retry configuration,
including any credentials, remains in browser memory only. The draft frontend can restore body-free start and retry actions after a reload
using only the resource URL and idempotency key in session storage.
Authenticated API and browser assessment submissions save only an allowlisted
non-sensitive configuration and the original user-bound idempotency key.
After a reload, the user must re-enter the same synthetic credentials and
authorization reference and confirm authorization again. Credentials, usernames,
and authorization references are never saved in browser storage. Session
storage does not survive closing the tab, and other body-bearing submissions
cannot be restored. Do not deploy the draft as a complete lifecycle solution.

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

## AWS SSM deployment document

The reviewed `SecureWiseDeployWorkers` definition is version-controlled at
`deploy/aws/ssm/SecureWiseDeployWorkers.yaml`. It preserves the supplied
deployment path: the existing lock, clean checkout, trusted `main` fetch,
worktree build, `securewise-worker:local` image tag, systemd service names,
website egress service, and local rollback tag. It does not change IAM,
database grants, network policy, or worker isolation.

The workflow passes the successful main-branch commit as `ExpectedRevision`.
The SSM document refuses to deploy if that SHA is invalid or no longer matches
the fetched `main` head, builds it into the worker image as
`SECUREWISE_WORKER_REVISION`, then restarts the existing services. The worker
container startup performs its configured runtime-image preparation before it
registers online. The document verifies service state and that both worker
containers run the deployed image, then executes
`manage.py securewise_worker --verify-running --expected-revision <revision>`
inside both containers as their non-root runtime user. Each check queries the
database, verifies restricted `auth_user` permissions, checks a fresh
matching worker heartbeat, and probes runtime readiness and live egress proof.
The deployment validates both reports with
`scripts/validate_securewise_worker_health.py` in the main image, but emits
only the primary worker's sanitized `SECUREWISE_WORKER_HEALTH=` line.
GitHub Actions runs the same validator against that report before declaring
deployment successful.

The host image build is bounded to 20 minutes, worker readiness to 16 minutes
40 seconds, and each service stop/start used for deployment or rollback to
2 minutes. The SSM shell step has a 55-minute timeout; GitHub waits up to 55
minutes 50 seconds in a 60-minute job, within the existing one-hour AWS role
session. This leaves time for the bounded rollback to restore the prior image
and revision rather than letting an unbounded build or health loop consume
the entire deployment window.

### Reviewed SSM document update

Do not run these commands as part of application CI or without the normal
production approval. First verify the AWS account/role and save the current
default version for rollback:

```sh
aws sts get-caller-identity
aws ssm describe-document --name SecureWiseDeployWorkers --region eu-central-1 \
  --query 'Document.{DefaultVersion:DefaultVersion,LatestVersion:LatestVersion,Status:Status}' --output table
PREVIOUS_DEFAULT=$(aws ssm describe-document --name SecureWiseDeployWorkers --region eu-central-1 \
  --query 'Document.DefaultVersion' --output text)
aws ssm get-document --name SecureWiseDeployWorkers --document-version "$PREVIOUS_DEFAULT" \
  --document-format YAML --region eu-central-1 --query Content --output text
```

Review the version-controlled file and verify that the AWS account is the
intended production account. Update the existing document (do not create a
replacement), inspect the new version, and explicitly make it the default:

```sh
aws ssm update-document --name SecureWiseDeployWorkers \
  --document-format YAML \
  --document-version '$LATEST' \
  --content file://deploy/aws/ssm/SecureWiseDeployWorkers.yaml \
  --region eu-central-1
NEW_VERSION=$(aws ssm describe-document --name SecureWiseDeployWorkers --region eu-central-1 \
  --query 'Document.LatestVersion' --output text)
aws ssm get-document --name SecureWiseDeployWorkers --document-version "$NEW_VERSION" \
  --document-format YAML --region eu-central-1 --query Content --output text
aws ssm update-document-default-version --name SecureWiseDeployWorkers \
  --document-version "$NEW_VERSION" --region eu-central-1
aws ssm describe-document --name SecureWiseDeployWorkers --region eu-central-1 \
  --query 'Document.{DefaultVersion:DefaultVersion,LatestVersion:LatestVersion,Status:Status}' --output table
```

Merge PR #94 before promoting this document: the currently deployed worker
image does not yet contain the post-start verification command. The first
automatic invocation from the merged workflow will be rejected by the old
document because it does not accept `ExpectedRevision`; this happens before
the host command runs. After promoting and verifying the new SSM default,
retry the failed deployment or dispatch the workflow on `main`:

```sh
gh workflow run securewise-worker-deployment.yml --ref main
```

Do not invoke the workflow until the new SSM version is the default.

### Rollback

If SSM document review or update fails, do not promote the new version. If it
was made default, restore the saved version:

```sh
aws ssm update-document-default-version --name SecureWiseDeployWorkers \
  --document-version "$PREVIOUS_DEFAULT" --region eu-central-1
```

The prior document version predates the required `ExpectedRevision` parameter,
so the updated GitHub workflow will fail closed before dispatching it. Revert
the paired workflow/code change before making further deployments with that
old document version. Never work around the mismatch by dropping the revision
or health checks.

On any post-restart health-report or timeout failure, the SSM document invokes
rollback explicitly. It stops both existing worker services, restores
`securewise-worker:local` from the saved `securewise-worker:rollback` image
tag and restores the previous revision markers before restarting the services.
For a reviewed manual rollback after a successful rollout, use the existing
host and lock, restore the rollback image tag, restart both services, and
verify the restored image and worker revision before resuming deployments:

```sh
sudo flock -n /run/lock/securewise-deploy.lock /bin/bash -c '
  revision=$(cat /opt/securewise/rollback-revision)
  test "${#revision}" -eq 40
  systemctl stop securewise-website-worker securewise-worker
  docker tag securewise-worker:rollback securewise-worker:local
  systemctl start securewise-worker securewise-website-worker
  systemctl is-active --quiet securewise-worker
  systemctl is-active --quiet securewise-website-worker
  systemctl is-active --quiet securewise-website-egress.service
  test "$(docker inspect -f "{{.Image}}" securewise-worker)" = "$(docker image inspect -f "{{.Id}}" securewise-worker:local)"
  test "$(docker inspect -f "{{.Image}}" securewise-website-worker)" = "$(docker image inspect -f "{{.Id}}" securewise-worker:local)"
  docker exec --user 10001:10001 securewise-worker \
    python manage.py securewise_worker --verify-running --expected-revision "$revision"
  printf "%s\n" "$revision" > /opt/securewise/revision
'
```

No broader IAM permissions are required. The worker check confirms that the
PostgreSQL worker role has no table privileges on `auth_user`; it does not
inspect or disclose other database grants.

## Recovery and retry policy

The existing 30-minute lease still recovers jobs left in `worker_claimed`
before execution. A job that was already running when its lease expires is
marked failed instead of being automatically replayed. A user must explicitly
retry it through the existing authorization-checked API, and retry is blocked
while a worker still reports a fresh active lease for that job. Database
connection errors use bounded reconnect backoff in the worker control loop;
they do not automatically re-run an assessment that entered execution.

When rolling back runtime configuration, disable the browser/API flags and
trusted digest entries, restore the previously reviewed worker revision, then
verify the matching revision and heartbeat. Do not rotate the shared
encryption key, alter worker database grants, or delete assessment records.
Remove only runtime images/resources verified to belong to SecureWise after
confirming that no active job uses them.

## Validation boundary

Unit tests exercise configuration gating, sanitized health reports, rootless
image preparation, isolated Playwright build context, stale-job behavior, and
bounded database reconnects. They do not prove that the SSM default version
has been updated, AWS workers or the production database are operational, or
live assessments execute successfully.
