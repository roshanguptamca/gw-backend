import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from apps.home_robo.models import Command

BASE = "/api/robo/v1/devices/"


@override_settings(HOME_ROBO_ENABLED=True, ROOT_URLCONF="tests.home_robo.urls")
class HomeRoboTests(APITestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(username="robo-owner", password="test-pass")
        self.other = User.objects.create_user(username="robo-other", password="test-pass")
        self.client.force_login(self.owner)
        response = self.client.post(
            BASE, {"name": "Simulator", "capabilities": ["expression.set", "movement.stop"]}, format="json"
        )
        self.assertEqual(response.status_code, 201)
        self.device = BASE + response.data["id"] + "/"
        self.token = response.data["device_token"]
        self.agent = APIClient()
        self.agent.credentials(HTTP_AUTHORIZATION="Bearer " + self.token)

    def queue(self, **overrides):
        data = {
            "request_id": str(uuid.uuid4()),
            "action": "expression.set",
            "parameters": {"expression": "happy"},
            "ttl_ms": 5000,
        }
        data.update(overrides)
        return self.client.post(self.device + "commands/", data, format="json")

    def claim(self):
        return self.agent.post(self.device + "commands/claim/", {}, format="json")

    def test_device_token_separate_and_hidden(self):
        self.assertNotIn("device_token", self.client.get(self.device).data)
        self.assertNotIn("token_digest", self.client.get(self.device).data)
        self.assertEqual(self.agent.get(self.device).status_code, 403)
        self.assertEqual(self.client.post(self.device + "heartbeat/", {}).status_code, 401)
        self.assertEqual(self.agent.post(self.device + "heartbeat/", {}).status_code, 200)
        self.assertIsNotNone(self.client.get(self.device).data["last_seen"])

    def test_owner_isolation_and_anonymous_denied(self):
        other = APIClient()
        other.force_login(self.other)
        self.assertEqual(other.get(BASE).data, [])
        self.assertEqual(other.get(self.device).status_code, 404)
        self.assertEqual(other.post(self.device + "commands/", {}, format="json").status_code, 404)
        self.assertEqual(APIClient().get(BASE).status_code, 403)

    def test_command_lifecycle_and_idempotency(self):
        request_id = str(uuid.uuid4())
        created = self.queue(request_id=request_id)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(self.queue(request_id=request_id).data["id"], created.data["id"])
        self.assertEqual(self.queue(request_id=request_id, ttl_ms=6000).status_code, 409)
        self.assertEqual(self.queue().status_code, 409)
        self.assertEqual(self.claim().data["state"], "claimed")
        self.assertEqual(self.claim().status_code, 204)
        payload = {"command_id": created.data["id"], "state": "succeeded"}
        self.assertEqual(self.agent.post(self.device + "events/", payload, format="json").data["state"], "succeeded")
        self.assertEqual(self.agent.post(self.device + "events/", payload, format="json").status_code, 200)
        payload["state"] = "failed"
        self.assertEqual(self.agent.post(self.device + "events/", payload, format="json").status_code, 409)

    def test_invalid_or_unsupported_commands(self):
        self.assertEqual(self.queue(parameters={"expression": "unknown"}).status_code, 400)
        self.assertEqual(self.queue(parameters={"expression": "happy", "extra": 1}).status_code, 400)
        self.assertEqual(self.queue(action="movement.forward", parameters={"duration_ms": 100}).status_code, 409)
        self.assertEqual(self.queue(ttl_ms=31000).status_code, 400)

    def test_expired_command_is_not_delivered(self):
        command = self.queue()
        Command.objects.filter(pk=command.data["id"]).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.claim().status_code, 204)
        self.assertEqual(Command.objects.get(pk=command.data["id"]).state, "expired")
        self.assertEqual(self.queue().status_code, 201)

    def test_ack_only_after_claim_and_before_expiry(self):
        command = self.queue()
        payload = {"command_id": command.data["id"], "state": "succeeded"}
        self.assertEqual(self.agent.post(self.device + "events/", payload, format="json").status_code, 409)
        self.claim()
        Command.objects.filter(pk=command.data["id"]).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.agent.post(self.device + "events/", payload, format="json").status_code, 409)

    def test_revocation_disables_commands(self):
        self.queue()
        self.assertEqual(self.client.delete(self.device).status_code, 204)
        self.assertEqual(self.claim().status_code, 401)
        self.assertEqual(self.queue().status_code, 409)

    def test_capability_removal_expires_queued_command(self):
        command = self.queue()
        response = self.client.put(self.device + "capabilities/", {"capabilities": []}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.claim().status_code, 204)
        self.assertEqual(Command.objects.get(pk=command.data["id"]).state, "expired")

    def test_token_not_valid_for_another_device(self):
        response = self.client.post(BASE, {"name": "Other", "capabilities": []}, format="json")
        self.assertEqual(response.status_code, 201)
        other = BASE + response.data["id"] + "/heartbeat/"
        self.assertEqual(self.agent.post(other, {}).status_code, 401)

    @override_settings(HOME_ROBO_ENABLED=False)
    def test_disabled_returns_404(self):
        self.assertEqual(self.client.get(BASE).status_code, 404)
        self.assertEqual(self.agent.post(self.device + "heartbeat/", {}).status_code, 404)
