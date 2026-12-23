import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts import discover_securewise_worker, wait_for_render_deployment
from scripts.validate_securewise_worker_health import validate_reports

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SSM_DOCUMENT_PATH = REPOSITORY_ROOT / "deploy/aws/ssm/SecureWiseDeployWorkers.yaml"


def _load_document():
    return yaml.safe_load(SSM_DOCUMENT_PATH.read_text(encoding="utf-8"))


def _deployment_script(document):
    command = document["mainSteps"][0]["inputs"]["runCommand"][0]
    match = re.search(
        r"/bin/bash -s <<'SECUREWISE_DEPLOY_BASH'\n(.*?)\nSECUREWISE_DEPLOY_BASH\s*$",
        command,
        re.DOTALL,
    )
    assert match is not None
    return match.group(1)


def test_ssm_document_preserves_deployment_path_and_verifies_worker_health():
    document = _load_document()
    script = _deployment_script(document)
    normalized_script = " ".join(script.replace("\\\n", " ").split())

    assert document["schemaVersion"] == "2.2"
    assert document["parameters"]["ExpectedRevision"]["allowedPattern"] == "^[0-9a-f]{40}$"
    assert document["mainSteps"][0]["inputs"]["timeoutSeconds"] == "3300"
    assert "flock -n 9" in script
    assert "cd /opt/securewise/gw-backend" in script
    assert "refs/heads/main" in script
    assert "docker build --quiet \\\n" in script
    assert '--build-arg "SECUREWISE_WORKER_REVISION=$revision"' in script
    assert "systemctl is-active --quiet securewise-website-egress.service" in script
    assert "docker inspect -f '{{.State.Running}}' securewise-worker" in script
    assert "systemctl disable securewise-website-worker" in script
    assert "systemctl start securewise-worker securewise-website-worker" not in script
    drain_at = script.index("--drain --drain-timeout 600")
    stop_at = script.index("systemctl stop securewise-website-worker securewise-worker")
    assert drain_at < stop_at
    assert script.count("--resume-queue") == 2
    assert "securewise-worker:rollback" in script
    assert "read_worker_health_report" in script
    assert "--expected-count 1" in script
    assert "timeout 1200s docker build --quiet" in script
    assert "health_deadline=$((SECONDS + 1000))" in script
    assert (
        'if [[ "$health_verified" != true ]]; then echo "SecureWise worker did not pass '
        'post-restart health verification." >&2 rollback fi'
    ) in normalized_script
    assert (
        "docker exec --user 10001:10001 securewise-worker python manage.py securewise_worker "
        '--verify-running --expected-revision "$revision"'
    ) in normalized_script
    assert "printf '%s\\n' \"$health_report\"" in script


def test_deployment_document_script_is_valid_bash():
    script = _deployment_script(_load_document())
    result = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True, check=False)
    assert result.returncode == 0, result.stderr


def test_github_deployment_passes_expected_revision_to_ssm():
    workflow_text = (REPOSITORY_ROOT / ".github/workflows/securewise-worker-deployment.yml").read_text(encoding="utf-8")
    workflow = yaml.load(
        workflow_text,
        Loader=yaml.BaseLoader,
    )
    step = next(step for step in workflow["jobs"]["deploy"]["steps"] if step.get("name") == "Deploy and verify workers")

    assert '[[ "$EXPECTED_REVISION" =~ ^[0-9a-f]{40}$ ]]' in step["run"]
    assert '--parameters "ExpectedRevision=$EXPECTED_REVISION"' in step["run"]
    assert "--timeout-seconds 60" in step["run"]
    assert "seq 1 348" in step["run"]
    assert "validate_securewise_worker_health.py --expected-revision" in step["run"]
    assert "--expected-count 1" in step["run"]
    deploy_job = workflow["jobs"]["deploy"]
    assert deploy_job["timeout-minutes"] == "130"
    assert deploy_job["environment"] == "Production"
    assert "required_reviewers" not in workflow_text
    assert "prevent_self_review" not in workflow_text
    assert "vars.SECUREWISE_WORKER_DEPLOYMENT_ENABLED" not in deploy_job["if"]
    assert workflow["on"]["workflow_run"]["workflows"] == ["Backend CI"]
    assert workflow["on"]["workflow_run"]["branches"] == ["main"]
    assert "github.event.workflow_run.head_branch == 'main'" in deploy_job["if"]
    assert "workflow_dispatch" in workflow["on"]
    assert "github.ref == 'refs/heads/main'" in deploy_job["if"]
    step_names = [step.get("name", step.get("uses")) for step in deploy_job["steps"]]
    assert step_names.index("Wait for production backend and database migrations") < step_names.index(
        "aws-actions/configure-aws-credentials@v4"
    )
    assert step_names.index("aws-actions/configure-aws-credentials@v4") < step_names.index("Deploy and verify workers")
    render_step = next(
        step
        for step in deploy_job["steps"]
        if step.get("name") == "Wait for production backend and database migrations"
    )
    assert render_step["env"]["RENDER_API_KEY"] == "${{ secrets.RENDER_API_KEY }}"
    checkout_step = next(step for step in deploy_job["steps"] if step.get("uses") == "actions/checkout@v4")
    assert checkout_step["with"]["persist-credentials"] == "false"
    aws_step = next(
        step for step in deploy_job["steps"] if step.get("uses") == "aws-actions/configure-aws-credentials@v4"
    )
    assert aws_step["with"]["aws-region"] == "eu-central-1"
    assert "allowed-account-ids" not in aws_step["with"]
    assert step_names.index("Verify AWS account") < step_names.index("Discover existing worker")
    assert step_names.index("Discover existing worker") < step_names.index("Reconcile missing worker")
    assert step_names.index("Discover existing worker") < step_names.index("Wait for worker readiness")
    assert step_names.index("Wait for worker readiness") < step_names.index("Refresh AWS credentials for deployment")
    assert step_names.index("Refresh AWS credentials for deployment") < step_names.index("Deploy and verify workers")
    readiness = next(step for step in deploy_job["steps"] if step.get("name") == "Wait for worker readiness")
    reconciliation = next(step for step in deploy_job["steps"] if step.get("name") == "Reconcile missing worker")
    assert reconciliation["if"] == "steps.worker.outputs.instance_id == ''"
    assert reconciliation["run"] == "python3 scripts/reconcile_securewise_worker.py"
    assert "aws ec2 wait instance-status-ok" in readiness["run"]
    assert "describe-instance-information" in readiness["run"]
    refreshed = next(
        step for step in deploy_job["steps"] if step.get("name") == "Refresh AWS credentials for deployment"
    )
    assert refreshed["with"]["unset-current-credentials"] == "true"
    assert "commits/main" in step["run"]
    assert "scheduled termination may interrupt assessments" in step["run"]
    ci_step = next(step for step in deploy_job["steps"] if step.get("name") == "Verify latest main revision and CI")
    assert "head_sha=$revision" in ci_step["run"]
    assert '.conclusion == "success"' in ci_step["run"]

    auth_workflow = yaml.load(
        (REPOSITORY_ROOT / ".github/workflows/securewise-aws-oidc.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    assert "workflow_dispatch" in auth_workflow["on"]
    assert "push" not in auth_workflow["on"]
    auth_step = next(
        step for step in auth_workflow["jobs"]["authenticate"]["steps"] if step.get("name") == "Authenticate to AWS"
    )
    assert auth_step["with"]["aws-region"] == "eu-central-1"
    assert "allowed-account-ids" not in auth_step["with"]


def test_worker_discovery_requires_a_unique_running_instance():
    instance = {
        "InstanceId": "i-" + "a" * 17,
        "State": {"Name": "running"},
        "Tags": [{"Key": key, "Value": value} for key, value in discover_securewise_worker.REQUIRED_TAGS.items()],
        "LaunchTemplate": {"LaunchTemplateId": "lt-084263eca0ebfea92", "Version": "4"},
    }
    response = {"Reservations": [{"Instances": [instance]}]}
    assert discover_securewise_worker.select_worker(response)[0] == instance["InstanceId"]
    instance["State"]["Name"] = "stopped"
    assert discover_securewise_worker.select_worker(response)[0] is None
    response["Reservations"][0]["Instances"].append(instance)
    with pytest.raises(ValueError, match="Multiple tagged workers"):
        discover_securewise_worker.select_worker(response)
    assert discover_securewise_worker.select_worker({"Reservations": []})[0] is None


def test_worker_discovery_rejects_unverified_template_and_tags():
    instance = {
        "InstanceId": "i-" + "a" * 17,
        "State": {"Name": "running"},
        "Tags": [{"Key": key, "Value": value} for key, value in discover_securewise_worker.REQUIRED_TAGS.items()],
        "LaunchTemplate": {"LaunchTemplateId": "lt-084263eca0ebfea92", "Version": "4"},
    }
    response = {"Reservations": [{"Instances": [instance]}]}
    instance["LaunchTemplate"]["Version"] = "6"
    with pytest.raises(ValueError, match="identity"):
        discover_securewise_worker.select_worker(response)
    instance["LaunchTemplate"]["Version"] = "4"
    instance["Tags"].pop()
    with pytest.raises(ValueError, match="identity"):
        discover_securewise_worker.select_worker(response)


@pytest.mark.parametrize(
    ("current_main", "conclusions", "success"),
    [
        ("a", ["success"], True),
        ("b", ["success"], False),
        ("a", ["success", "failure"], False),
        ("a", [], False),
    ],
)
def test_revision_gate_requires_latest_main_and_successful_push_ci(tmp_path, current_main, conclusions, success):
    workflow = yaml.load(
        (REPOSITORY_ROOT / ".github/workflows/securewise-worker-deployment.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    run = next(
        step["run"]
        for step in workflow["jobs"]["deploy"]["steps"]
        if step.get("name") == "Verify latest main revision and CI"
    )
    bin_path = tmp_path / "bin"
    bin_path.mkdir()
    stubs = {
        "git": '#!/bin/sh\nprintf "%s\\n" "$CHECKOUT"\n',
        "gh": """\
#!/bin/sh
case "$*" in *commits/main*) echo "$MAIN" ;; *) printf '%s\\n' "$RUNS" ;; esac
""",
    }
    for name, contents in stubs.items():
        stub = bin_path / name
        stub.write_text(contents, encoding="utf-8")
        stub.chmod(0o755)
    revision = "a" * 40
    runs = [
        {"head_sha": revision, "run_number": n, "run_attempt": 1, "status": "completed", "conclusion": conclusion}
        for n, conclusion in enumerate(conclusions, start=1)
    ]
    output = tmp_path / "output"
    result = subprocess.run(
        ["bash", "-c", run],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        env={
            **os.environ,
            "PATH": f"{bin_path}:{os.environ['PATH']}",
            "CHECKOUT": revision,
            "MAIN": current_main * 40,
            "RUNS": json.dumps({"workflow_runs": runs}),
            "REPOSITORY": "example/repo",
            "GITHUB_OUTPUT": str(output),
        },
    )
    assert (result.returncode == 0) is success
    if success:
        assert output.read_text(encoding="utf-8") == f"revision={revision}\n"
    else:
        assert not output.exists()


def test_worker_discovery_never_starts_or_provisions_instances(monkeypatch, tmp_path):
    seen = []

    def describe(command, **kwargs):
        seen.append(command)
        return subprocess.CompletedProcess(command, 0, stdout='{"Reservations": []}', stderr="")

    monkeypatch.setattr(discover_securewise_worker.subprocess, "run", describe)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    monkeypatch.setenv("EXPECTED_REVISION", "a" * 40)
    assert discover_securewise_worker.main() == 0
    assert "Name=tag:Project,Values=SecureWise" in seen[0]
    assert "Name=tag:Environment,Values=production" in seen[0]
    assert "Name=tag:Name,Values=securewise-prod-worker-01" in seen[0]
    assert "Name=instance-state-name,Values=pending,running,stopping,stopped,shutting-down" in seen[0]
    assert "deployment deferred" in (tmp_path / "summary").read_text()
    assert all("describe-instances" in command for command in seen)


@pytest.mark.parametrize(("ssm_status", "success"), [("Online", True), ("ConnectionLost", False)])
def test_readiness_waits_for_ec2_and_ssm(tmp_path, ssm_status, success):
    workflow = yaml.load(
        (REPOSITORY_ROOT / ".github/workflows/securewise-worker-deployment.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    run = next(
        step["run"] for step in workflow["jobs"]["deploy"]["steps"] if step.get("name") == "Wait for worker readiness"
    )
    bin_path = tmp_path / "bin"
    bin_path.mkdir()
    aws = bin_path / "aws"
    aws.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$*" >>"$CALL_LOG"\n'
        'case "$1 $2" in "ec2 wait") exit 0 ;; '
        '"ssm describe-instance-information") echo "$SSM_STATUS" ;; *) exit 1 ;; esac\n',
        encoding="utf-8",
    )
    aws.chmod(0o755)
    sleep = bin_path / "sleep"
    sleep.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    sleep.chmod(0o755)
    result = subprocess.run(
        ["bash", "-c", run],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        env={
            **os.environ,
            "PATH": f"{bin_path}:{os.environ['PATH']}",
            "INSTANCE_ID": "i-" + "a" * 17,
            "SSM_STATUS": ssm_status,
            "CALL_LOG": str(tmp_path / "calls"),
        },
    )
    assert (result.returncode == 0) is success
    calls = (tmp_path / "calls").read_text(encoding="utf-8")
    assert calls.index("ec2 wait") < calls.index("ssm describe-instance-information")


@pytest.mark.parametrize(
    ("account", "status_error", "expected_success", "sent"),
    [
        ("825834484046", "", True, True),
        ("000000000000", "", False, False),
        ("825834484046", "AccessDenied", False, True),
    ],
)
def test_deployment_script_uses_discovered_instance_and_fails_closed(
    tmp_path, account, status_error, expected_success, sent
):
    workflow = yaml.load(
        (REPOSITORY_ROOT / ".github/workflows/securewise-worker-deployment.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    steps = workflow["jobs"]["deploy"]["steps"]
    run = next(step["run"] for step in steps if step.get("name") == "Deploy and verify workers")
    bin_path = tmp_path / "bin"
    bin_path.mkdir()
    stubs = {
        "gh": '#!/bin/sh\nprintf "%s\\n" "$EXPECTED_REVISION"\n',
        "aws": """\
#!/bin/sh
printf '%s\\n' "$*" >>"$CALL_LOG"
case "$1 $2" in
  "sts get-caller-identity") printf '%s\\n' "$ACCOUNT" ;;
  "ssm send-command") echo command-id ;;
  "ssm get-command-invocation")
    if [ -n "$STATUS_ERROR" ]; then echo "$STATUS_ERROR" >&2; exit 1; fi
    case "$*" in *StandardOutputContent*) echo health-report ;; *) echo Success ;; esac ;;
  *) exit 1 ;;
esac
""",
        "python3": "#!/bin/sh\ncat >/dev/null\n",
    }
    for name, contents in stubs.items():
        stub = bin_path / name
        stub.write_text(contents, encoding="utf-8")
        stub.chmod(0o755)
    instance_id = "i-" + "a" * 17
    result = subprocess.run(
        ["bash", "-c", run],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        env={
            **os.environ,
            "PATH": f"{bin_path}:{os.environ['PATH']}",
            "EXPECTED_REVISION": "b" * 40,
            "INSTANCE_ID": instance_id,
            "REPOSITORY": "example/repo",
            "ACCOUNT": account,
            "STATUS_ERROR": status_error,
            "CALL_LOG": str(tmp_path / "calls"),
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        },
    )
    assert (result.returncode == 0) is expected_success
    calls = (tmp_path / "calls").read_text(encoding="utf-8")
    assert ("ssm send-command" in calls) is sent
    if sent:
        assert f"--instance-ids {instance_id}" in calls
    if expected_success:
        assert "drain-aware termination remains outstanding" in (tmp_path / "summary").read_text()
    if status_error:
        assert "Unable to read SSM command status" in result.stdout


def test_proposed_deployment_policy_limits_ssm_to_document_and_worker_tags():
    policy = json.loads(
        (REPOSITORY_ROOT / "deploy/aws/iam/SecureWiseRestrictedDeployment.proposed.json").read_text(encoding="utf-8")
    )
    statements = {statement["Sid"]: statement for statement in policy["Statement"]}
    document = statements["UseOnlyDeploymentDocument"]
    workers = statements["TargetOnlyTaggedWorkers"]
    assert document["Action"] == workers["Action"] == "ssm:SendCommand"
    assert document["Resource"].endswith(":document/SecureWiseDeployWorkers")
    assert workers["Resource"].endswith(":instance/*")
    assert workers["Condition"]["StringEquals"] == {
        "ssm:resourceTag/Project": "SecureWise",
        "ssm:resourceTag/Environment": "production",
        "ssm:resourceTag/Name": "securewise-prod-worker-01",
    }
    assert statements["ReadWorkerAndCommandState"]["Condition"]["StringEquals"]["aws:RequestedRegion"] == "eu-central-1"
    assert set(statements["ReadWorkerAndCommandState"]["Action"]) == {
        "ec2:DescribeInstances",
        "ec2:DescribeInstanceStatus",
        "ssm:DescribeInstanceInformation",
        "ssm:GetCommandInvocation",
    }


def test_postgresql_concurrency_job_runs_the_unmodified_global_claim_test():
    workflow = yaml.load(
        (REPOSITORY_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    job = workflow["jobs"]["postgres-concurrency"]

    assert job["env"]["DB_ENGINE"] == "postgresql"
    assert job["env"]["SECUREWISE_REQUIRE_POSTGRESQL_TEST"] == "1"
    assert job["services"]["postgres"]["image"] == "postgres:16"
    assert "test_two_workers_starting_together_claim_at_most_one_assessment" in job["steps"][-1]["run"]
    assert "test_global_queue_slot_serializes_different_workers" in job["steps"][-1]["run"]


def test_render_wait_requires_the_exact_main_revision_to_be_live(monkeypatch):
    revision = "a" * 40
    requests = []
    responses = iter(
        [
            [
                {
                    "service": {
                        "id": "srv-example123",
                        "name": "gw-backend",
                        "branch": "main",
                        "repo": "https://github.com/roshanguptamca/gw-backend",
                    }
                }
            ],
            [{"deploy": {"id": "dep-building", "commit": {"id": revision}, "status": "build_in_progress"}}],
            [{"deploy": {"id": "dep-live", "commit": {"id": revision}, "status": "live"}}],
        ]
    )

    def fake_request(path, api_key):
        requests.append((path, api_key))
        return next(responses)

    monkeypatch.setattr(wait_for_render_deployment, "_request_json", fake_request)
    monkeypatch.setattr(wait_for_render_deployment.time, "sleep", lambda _: None)

    result = wait_for_render_deployment.wait_for_render_deployment("synthetic-render-key", revision)

    assert result == {"deployment_id": "dep-live", "revision": revision}
    assert all(api_key == "synthetic-render-key" for _, api_key in requests)
    assert "/services/srv-example123/deploys?limit=100" in requests[1][0]


def test_render_backend_migration_runs_before_live_deployment():
    blueprint = yaml.safe_load((REPOSITORY_ROOT / "render.yaml").read_text(encoding="utf-8"))
    backend = next(service for service in blueprint["services"] if service["name"] == "gw-backend")

    assert "python manage.py migrate --noinput" in backend["buildCommand"]
    assert backend["healthCheckPath"] == "/api/accounts/session/"


def test_render_wait_rejects_failed_backend_deployment(monkeypatch):
    revision = "b" * 40
    responses = iter(
        [
            [
                {
                    "service": {
                        "id": "srv-example123",
                        "name": "gw-backend",
                        "branch": "main",
                        "repo": "https://github.com/roshanguptamca/gw-backend",
                    }
                }
            ],
            [{"deploy": {"id": "dep-failed", "commit": {"id": revision}, "status": "build_failed"}}],
        ]
    )
    monkeypatch.setattr(wait_for_render_deployment, "_request_json", lambda *args: next(responses))

    with pytest.raises(RuntimeError, match="build_failed"):
        wait_for_render_deployment.wait_for_render_deployment("synthetic-render-key", revision)


def test_render_wait_rejects_a_backend_service_from_an_untrusted_repository(monkeypatch):
    revision = "c" * 40
    monkeypatch.setattr(
        wait_for_render_deployment,
        "_request_json",
        lambda *args: [
            {
                "service": {
                    "id": "srv-example123",
                    "name": "gw-backend",
                    "branch": "main",
                    "repo": "https://example.invalid/roshanguptamca/gw-backend",
                }
            }
        ],
    )

    with pytest.raises(RuntimeError, match="not configured for the production backend"):
        wait_for_render_deployment.wait_for_render_deployment("synthetic-render-key", revision)


def test_worker_image_receives_deployed_revision_at_build_time():
    dockerfile = (REPOSITORY_ROOT / "Dockerfile.securewise-worker").read_text(encoding="utf-8")

    assert "ARG SECUREWISE_WORKER_REVISION=" in dockerfile
    assert "SECUREWISE_WORKER_REVISION=${SECUREWISE_WORKER_REVISION}" in dockerfile


def _health_report(revision, *, capabilities=(), configuration=None, images=None, fresh_egress=False):
    return {
        "database_connected": True,
        "restricted_auth_table_access": "verified",
        "heartbeat_age_seconds": 4,
        "active_worker_count": 1,
        "credential_encryption_compatible": True,
        "worker_profile": "standard",
        "docker_available": True,
        "worker_revision": revision,
        "capabilities": list(
            set(capabilities) | {"sast", "sca", "secrets", "iac", "api", "dast", "container", "playwright"}
        ),
        "isolation_capabilities": (["docker_rootless"]),
        "runtime_images": images or {"api_request_runner": False, "playwright": True},
        "runtime_configuration": configuration or {"authenticated_api": False, "browser": False},
        "host_egress_proof_fresh": fresh_egress,
    }


def test_health_validator_requires_one_full_worker_report():
    revision = "a" * 40
    primary = _health_report(
        revision,
        capabilities=["autopentest_authenticated_api"],
        configuration={"authenticated_api": True, "browser": False},
        images={"api_request_runner": True, "playwright": True},
    )
    validated = validate_reports(
        ["SECUREWISE_WORKER_HEALTH=" + json.dumps(primary)],
        revision,
        expected_count=1,
    )

    assert len(validated) == 1
    primary["runtime_images"]["playwright"] = False
    with pytest.raises(ValueError, match="browser capability lacks"):
        validate_reports(["SECUREWISE_WORKER_HEALTH=" + json.dumps(primary)], revision, expected_count=1)
    primary["runtime_images"]["playwright"] = True
    primary["docker_available"] = False
    with pytest.raises(ValueError, match="rootless Docker"):
        validate_reports(
            ["SECUREWISE_WORKER_HEALTH=" + json.dumps(primary)],
            revision,
            expected_count=1,
        )


def test_ssm_health_failure_explicitly_restores_previous_image_and_revision(tmp_path):
    revision = "a" * 40
    previous_revision = "b" * 40
    securewise_root = tmp_path / "opt" / "securewise"
    repo_path = securewise_root / "gw-backend"
    repo_path.mkdir(parents=True)
    lock_path = tmp_path / "run" / "lock" / "securewise-deploy.lock"
    lock_path.parent.mkdir(parents=True)
    (securewise_root / "revision").write_text(previous_revision, encoding="utf-8")
    (securewise_root / "rollback-revision").write_text("c" * 40, encoding="utf-8")

    bin_path = tmp_path / "bin"
    bin_path.mkdir()
    image_state = tmp_path / "current-image"
    image_state.write_text("sha256:old", encoding="utf-8")
    call_log = tmp_path / "calls.log"

    stubs = {
        "docker": """\
#!/bin/sh
printf 'docker %s\\n' "$*" >>"$CALL_LOG"
if [ "$1" = "image" ] && [ "$2" = "inspect" ]; then
  cat "$IMAGE_STATE"
  exit 0
fi
if [ "$1" = "inspect" ]; then
  if [ "$3" = "{{.State.Running}}" ]; then
    echo true
  else
    cat "$IMAGE_STATE"
  fi
  exit 0
fi
if [ "$1" = "tag" ] && [ "$3" = "securewise-worker:local" ]; then
  if [ "$2" = "securewise-worker:$EXPECTED_REVISION" ]; then
    echo sha256:new >"$IMAGE_STATE"
  else
    printf '%s\\n' "$2" >"$IMAGE_STATE"
  fi
fi
if [ "$1" = "exec" ]; then
  case "$*" in *--drain*) exit 0 ;; esac
  exit 1
fi
exit 0
""",
        "git": """\
#!/bin/sh
case "$*" in
  "status --porcelain") ;;
  "rev-parse FETCH_HEAD") printf '%s\\n' "$EXPECTED_REVISION" ;;
esac
exit 0
""",
        "flock": "#!/bin/sh\nexit 0\n",
        "sleep": "#!/bin/sh\nexit 0\n",
        "systemctl": '#!/bin/sh\nprintf \'systemctl %s\\n\' "$*" >>"$CALL_LOG"\nexit 0\n',
        "timeout": '#!/bin/sh\nshift\nexec "$@"\n',
    }
    for name, contents in stubs.items():
        stub_path = bin_path / name
        stub_path.write_text(contents, encoding="utf-8")
        stub_path.chmod(0o755)

    script = _deployment_script(_load_document())
    script = script.replace("{{ ExpectedRevision }}", revision)
    script = script.replace("/opt/securewise", str(securewise_root))
    script = script.replace("/run/lock/securewise-deploy.lock", str(lock_path))
    script = script.replace("health_deadline=$((SECONDS + 1000))", "health_deadline=$((SECONDS + 1))")
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
        env={
            **os.environ,
            "PATH": f"{bin_path}:{os.environ['PATH']}",
            "CALL_LOG": str(call_log),
            "IMAGE_STATE": str(image_state),
            "EXPECTED_REVISION": revision,
        },
    )

    assert result.returncode != 0
    assert image_state.read_text(encoding="utf-8").strip() == "sha256:old"
    assert (securewise_root / "revision").read_text(encoding="utf-8").strip() == previous_revision
    assert (securewise_root / "rollback-revision").read_text(encoding="utf-8").strip() == previous_revision
    calls = call_log.read_text(encoding="utf-8")
    assert "docker tag sha256:old securewise-worker:local" in calls
    assert "systemctl disable securewise-website-worker" in calls
    assert "systemctl start securewise-worker" in calls
