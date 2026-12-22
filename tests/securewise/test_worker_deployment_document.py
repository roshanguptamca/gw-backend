import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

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
    assert "docker build \\\n" in script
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
    assert "timeout 1200s docker build" in script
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
    workflow = yaml.load(
        (REPOSITORY_ROOT / ".github/workflows/securewise-worker-deployment.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    step = next(step for step in workflow["jobs"]["deploy"]["steps"] if step.get("name") == "Deploy and verify workers")

    assert '[[ ! "$EXPECTED_REVISION" =~ ^[0-9a-f]{40}$ ]]' in step["run"]
    assert '--parameters "ExpectedRevision=$EXPECTED_REVISION"' in step["run"]
    assert "--timeout-seconds 3300" in step["run"]
    assert "seq 1 335" in step["run"]
    assert "validate_securewise_worker_health.py --expected-revision" in step["run"]
    assert "--expected-count 1" in step["run"]
    deploy_job = workflow["jobs"]["deploy"]
    assert deploy_job["timeout-minutes"] == "60"
    checkout_step = next(step for step in deploy_job["steps"] if step.get("uses") == "actions/checkout@v4")
    assert checkout_step["with"]["persist-credentials"] == "false"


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
        "capabilities": list(set(capabilities) | {"sast", "sca", "secrets", "iac", "api", "dast", "container"}),
        "isolation_capabilities": (["docker_rootless"]),
        "runtime_images": images or {"api_request_runner": False, "playwright": False},
        "runtime_configuration": configuration or {"authenticated_api": False, "browser": False},
        "host_egress_proof_fresh": fresh_egress,
    }


def test_health_validator_requires_one_full_worker_report():
    revision = "a" * 40
    primary = _health_report(
        revision,
        capabilities=["autopentest_authenticated_api"],
        configuration={"authenticated_api": True, "browser": False},
        images={"api_request_runner": True, "playwright": False},
    )
    validated = validate_reports(
        ["SECUREWISE_WORKER_HEALTH=" + json.dumps(primary)],
        revision,
        expected_count=1,
    )

    assert len(validated) == 1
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
