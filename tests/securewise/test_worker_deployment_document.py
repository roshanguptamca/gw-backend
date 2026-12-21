import re
import subprocess
from pathlib import Path

import yaml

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
    assert "flock -n 9" in script
    assert "cd /opt/securewise/gw-backend" in script
    assert "refs/heads/main" in script
    assert "docker build \\\n" in script
    assert '--build-arg "SECUREWISE_WORKER_REVISION=$revision"' in script
    assert "systemctl is-active --quiet securewise-website-egress.service" in script
    assert "docker inspect -f '{{.State.Running}}' securewise-worker" in script
    assert "docker inspect -f '{{.State.Running}}' securewise-website-worker" in script
    assert "securewise-worker:rollback" in script
    assert "read_worker_health_report securewise-worker" in script
    assert "read_worker_health_report securewise-website-worker" in script
    assert (
        'docker exec --user 10001:10001 "$container" python manage.py securewise_worker '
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


def test_worker_image_receives_deployed_revision_at_build_time():
    dockerfile = (REPOSITORY_ROOT / "Dockerfile.securewise-worker").read_text(encoding="utf-8")

    assert "ARG SECUREWISE_WORKER_REVISION=" in dockerfile
    assert "SECUREWISE_WORKER_REVISION=${SECUREWISE_WORKER_REVISION}" in dockerfile
