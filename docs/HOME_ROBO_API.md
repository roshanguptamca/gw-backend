# Home Robo API (simulation-only MVP)

An opt-in Django app under `/api/robo/v1/`. It does not import, change, trigger, or call Speaking Buddy, OpenAI, or any device driver. Existing Buddy APIs and frontends remain untouched. No new infrastructure or package dependencies.

## Local setup

1. Set `HOME_ROBO_ENABLED=true` before starting Django **locally**, never enable in production until review.
2. Run `python manage.py migrate home_robo` and start Django.
3. Sign into GuideWisey using a local account and use the session cookie and CSRF header for owner endpoints. API descriptions are in `/api/docs/` when enabled.
4. Register a virtual device using POST `/api/robo/v1/devices/` with `{"name":"Simulator","capabilities":["expression.set","movement.stop"]}`. Save the returned device token securely; it is returned only once and stored as a SHA-256 digest. Tokens are distinct from user sessions.
5. POST a command on the device's `commands/` endpoint, e.g.:

       {"request_id":"4cd7b5cf-38cc-4588-a2b9-87707f331de4","action":"expression.set","parameters":{"expression":"happy"},"ttl_ms":30000}

6. Run the simulator before expiry. Provide the token via the environment (do not commit it):

       python scripts/home_robo_simulator.py --device-id <returned-device-uuid>

   It sends a heartbeat, claims at most one command, prints the virtual action, and acknowledges it. No hardware commands are executed. Use an existing local session or Swagger to inspect commands.

## Contract

All paths below are relative to `/api/robo/v1/devices/`. Owner endpoints require session authentication + CSRF for unsafe operations. Device endpoints require Authorization: Bearer <device_token> scoped to their device UUID.

| Method | Path | Actor |
|---|---|---|
| GET / POST | / | Owner |
| GET / DELETE | {device_id}/ | Owner |
| PUT | {device_id}/capabilities/ | Owner |
| GET / POST | {device_id}/commands/ | Owner |
| POST | {device_id}/heartbeat/ | Device |
| POST | {device_id}/commands/claim/ | Device |
| POST | {device_id}/events/ | Device |

DELETE revokes the token and expires outstanding commands; it retains the audit records. Commands are idempotent by device plus client-generated request UUID. A changed payload with a reused ID returns 409. Claim is at-most-once with no automatic replay. Late or unclaimed acknowledgements are rejected, and identical completed acknowledgements are idempotent. Expiry is reconciled on command listing, submission, claim and acknowledgement.

Capabilities are limited to expression, light, head, simulated movement, audio, camera and distance. No actual camera/audio data is collected. Only one active command per device, max 10 registered devices per owner and 500 retained commands per device; these are conservative MVP limits, including revoked devices. Retention/rotation, dedicated rate limiting, concurrency/load validation and production operations are follow-up work. Device tokens can be revoked, not rotated in place.

## Safety and integration

This is a simulator contract, not a physical robot control service. A real adapter requires a separate review: local hardware interlocks and emergency stop, independent timeouts, fail-closed authentication, collision protection and secure pairing. Never send live movement from an AI response directly. Existing voice/AI integration is intentionally deferred and no automatic AI-generated commands are issued.

WebSocket transport is deferred: the existing backend runs WSGI, and adding ASGI/WebSockets would change infrastructure. REST polling avoids that change. With the feature off (default), production URL registration is omitted. New migrations only create Home Robo tables. No data migration of existing apps.

## Tests

`python -m pytest tests/home_robo/`

`python -m pytest tests/speaking_buddy/` must be run independently before merge because the existing main CI workflow excludes that folder from its default test job.
