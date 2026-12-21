#!/usr/bin/env bash
# Prepare an isolated runtime engine only; never registers a worker or claims a job.
set -euo pipefail
[[ "${1:-}" == "--prepare-only" && $# == 1 ]] || { echo "Usage: sudo bash $0 --prepare-only"; exit 2; }
[[ "$(id -u)" == 0 ]] || { echo "Run as root"; exit 2; }
source /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 && "$(uname -m)" == x86_64 ]] || { echo "Expected Ubuntu 24.04 AMD64"; exit 2; }
for cmd in rootlesskit slirp4netns newuidmap newgidmap docker curl gpg loginctl runuser; do command -v "$cmd" >/dev/null; done
version="$(docker version --format '{{.Server.Version}}')"
[[ "$version" == 29.1.3 ]] || { echo "Engine version must be reviewed before changing pin"; exit 2; }
repo="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
tmp="$(mktemp -d /tmp/securewise-runtime.XXXXXXXX)"
trap 'rm -rf "$tmp"' EXIT
chmod 755 "$tmp"
mkdir -p "$tmp/lists/partial"
curl -fsSL --max-time 30 https://download.docker.com/linux/ubuntu/gpg -o "$tmp/docker.asc"
fingerprint="$(gpg --batch --show-keys --with-colons "$tmp/docker.asc" 2>/dev/null | awk -F: '$1=="fpr" && !seen++ {print $10}')"
[[ "$fingerprint" == 9DC858229FC7DD38854AE2D88D81803C0EBFCD88 ]]
printf 'deb [arch=amd64 signed-by=%s/docker.asc] https://download.docker.com/linux/ubuntu noble stable\n' "$tmp" > "$tmp/docker.list"
opts=(-o "Dir::Etc::sourcelist=$tmp/docker.list" -o "Dir::Etc::sourceparts=-" -o "Dir::State::lists=$tmp/lists")
apt-get "${opts[@]}" update -qq
package="5:29.1.3-1~ubuntu.24.04~noble"
(cd "$tmp"; apt-get "${opts[@]}" download "docker-ce-rootless-extras=$package")
dpkg-deb -x "$tmp"/docker-ce-rootless-extras*.deb "$tmp/extracted"
bin=/opt/securewise-rootless-bin
install -d -m 755 "$bin"
for p in dockerd-rootless.sh dockerd-rootless-setuptool.sh; do
  install -m 755 "$tmp/extracted/usr/bin/$p" "$bin/$p"
done
ln -sfn /usr/bin/docker "$bin/docker"
u=securewise-runtime
home=/var/lib/securewise-runtime
if ! id "$u" >/dev/null 2>&1; then useradd --create-home --home-dir "$home" --shell /usr/sbin/nologin "$u"; fi
uid="$(id -u "$u")"
[[ "$uid" != 0 && "$(getent passwd "$u" | cut -d: -f6)" == "$home" ]]
if id -nG "$u" | tr ' ' '\n' | grep -qx docker; then echo "Runtime account must not have rootful Docker access"; exit 1; fi
chmod 700 "$home"
for file in /etc/subuid /etc/subgid; do
  awk -F: -v u="$u" '$1==u && $3>=65536 {ok=1} END{exit !ok}' "$file"
done
loginctl enable-linger "$u"
systemctl start "user@$uid.service"
test -S "/run/user/$uid/bus"
as_runtime() {
  runuser -u "$u" -- env -i HOME="$home" USER="$u" LOGNAME="$u" XDG_RUNTIME_DIR="/run/user/$uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" PATH="$bin:/usr/bin:/bin" DOCKER_HOST="unix:///run/user/$uid/docker.sock" "$@"
}
if ! as_runtime docker info >/dev/null 2>&1; then
  as_runtime timeout 120 dockerd-rootless-setuptool.sh install --force
fi
as_runtime docker info --format '{{json .SecurityOptions}}' | grep -q rootless
[[ "$(as_runtime docker info --format '{{.CgroupVersion}} {{.MemoryLimit}} {{.CPUCfsQuota}} {{.PidsLimit}}')" == "2 true true true" ]]
docker image inspect python:3.11-slim >/dev/null
docker save python:3.11-slim | as_runtime docker load
as_runtime docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges --user 10001:10001 --memory 128m --cpus .25 --pids-limit 32 python:3.11-slim python -c 'import os,socket; assert os.getuid()==10001; s=socket.socket(); s.settimeout(1); assert s.connect_ex(("192.0.2.1",443))!=0; assert not os.path.exists("/var/run/docker.sock")'
echo "Rootless API image and offline isolation preflight passed. No worker enabled."
# Limit the build context to reviewed committed runner files. No environment or credentials.
ctx="$tmp/playwright"
mkdir -p "$ctx"
git -C "$repo" archive HEAD Dockerfile.securewise-playwright apps/securewise/browser/runner.cjs | tar -xf - -C "$ctx"
test "$(df -Pk "$home" | awk 'NR==2 {print $4}')" -gt 6000000
as_runtime timeout 300 docker build --pull=false -f "$ctx/Dockerfile.securewise-playwright" -t securewise-playwright:1.57.0 "$ctx"
as_runtime docker image inspect securewise-playwright:1.57.0 --format 'Playwright image present: {{.Id}}'
as_runtime timeout 60 docker run --rm --network none --read-only --tmpfs /tmp:rw,nosuid,nodev,size=256m --shm-size 128m --cap-drop ALL --security-opt no-new-privileges --memory 1g --cpus 1 --pids-limit 128 --user 10001:10001 --entrypoint node securewise-playwright:1.57.0 -e 'const {chromium}=require("playwright"); (async()=>{const b=await chromium.launch({headless:true});try{const p=await b.newPage();await p.setContent("<h1>SecureWise fixture</h1>");if(await p.locator("h1").textContent()!=="SecureWise fixture")throw Error("fixture mismatch");console.log("Offline Chromium smoke passed")}finally{await b.close()}})().catch(e=>{console.error(e.message);process.exit(1)})'
echo "Preparation only complete. Dedicated ACC host, reviewed fixture, authorization and key checks remain mandatory before enabling advanced profiles."
