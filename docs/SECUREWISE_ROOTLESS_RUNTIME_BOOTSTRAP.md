# Prepare-only rootless runtime bootstrap (Ubuntu AWS worker)

Run only as an explicit operator preparation step on a disposable Ubuntu 24.04 AMD64 host with Docker 29.1.3, `uidmap`, `rootlesskit`, `slirp4netns`, systemd/logind, GPG, curl and git installed. The existing reviewed Python runner image must be cached in the rootful daemon. Allow only the reviewed package/image sources through the host egress policy.

From a reviewed checkout:

```sh
sudo bash scripts/prepare_securewise_rootless_runtime.sh --prepare-only
```

The script verifies Docker's signing key fingerprint, uses a temporary signed Ubuntu package source, extracts only version-matched rootless helper scripts, and leaves the existing Docker engine and global AppArmor policy intact. It uses a separate non-login account without membership in the rootful Docker group, verifies rootless and cgroup v2 resource controls, imports the existing Python runner image, builds the repository-pinned Playwright image from the two required committed files, and runs offline smoke checks. No application credentials or protected worker environment are passed to these containers.

This is **preparation, not activation**. The script does not register workers, change profiles, modify IAM or database credentials, enroll targets, authorize assessments, start scan jobs, or update launch templates. Do not mount the new socket in a production worker or enable API/browser features on a shared production-connected host. The advanced profiles require the dedicated ACC/disposable host review, trusted fixture repository digest, scoped authorization, synthetic test credentials, explicit operator approval and key/DB/egress checks described in [API worker guide](SECUREWISE_AUTOPENTEST_API_WORKER.md) and [runtime deployment](SECUREWISE_WORKER_RUNTIME_DEPLOYMENT.md).

The host must retain the existing one-hour termination rule. Images and account state are ephemeral on termination; re-run preparation on the next approved host. Stop the rootless user service and disable linger when returning a host to passive-only use; remove only known test resources after reviewing active jobs. The script is deliberately opt-in, not invoked by production CI or cloud-init.
