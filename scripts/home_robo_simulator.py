"""One-shot virtual device; no motors, media, AI calls or hardware access."""

import argparse
import json
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--device-id", required=True, type=uuid.UUID)
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    parts = urllib.parse.urlsplit(base)
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1")):
        parser.error("Use HTTPS except for localhost.")
    token = os.environ.get("HOME_ROBO_DEVICE_TOKEN")
    if not token:
        parser.error("HOME_ROBO_DEVICE_TOKEN is required.")

    # Do not forward device credentials to a redirected origin.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(NoRedirect())
    endpoint = f"{base}/api/robo/v1/devices/{args.device_id}/"

    def post(path, payload=None):
        request = urllib.request.Request(
            endpoint + path,
            data=json.dumps(payload or {}).encode(),
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(request, timeout=5) as response:
            return json.load(response) if response.status != 204 else None

    post("heartbeat/")
    command = post("commands/claim/")
    if command is None:
        print("No queued command.")
        return
    expires = datetime.fromisoformat(command["expires_at"].replace("Z", "+00:00"))
    if expires <= datetime.now(timezone.utc):
        print("Expired; ignored.")
        return
    print(f"Simulated action: {command['action']} ({command['id']})")
    post("events/", {"command_id": command["id"], "state": "succeeded"})
    print("Simulation acknowledged.")


if __name__ == "__main__":
    main()
