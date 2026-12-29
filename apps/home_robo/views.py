import hashlib
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.extensions import OpenApiAuthenticationExtension
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.authentication import BaseAuthentication, SessionAuthentication
from rest_framework.exceptions import AuthenticationFailed, NotFound
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Command, Device
from .serializers import (
    CapabilitySerializer,
    CommandInput,
    CommandSerializer,
    DeviceSerializer,
    EventSerializer,
    RegisterOutput,
    RegisterSerializer,
)

MAX_DEVICES = 10
MAX_COMMANDS = 500


def digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def refresh_expired(device):
    now = timezone.now()
    device.commands.filter(state__in=[Command.State.QUEUED, Command.State.CLAIMED], expires_at__lte=now).update(
        state=Command.State.EXPIRED, finished_at=now
    )


class EnabledView(APIView):
    def initial(self, request, *args, **kwargs):
        if not getattr(settings, "HOME_ROBO_ENABLED", False):
            raise NotFound()
        super().initial(request, *args, **kwargs)


class OwnerView(EnabledView):
    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAuthenticated]

    def device(self, request, device_id, lock=False):
        queryset = Device.objects.filter(owner=request.user)
        if lock:
            queryset = queryset.select_for_update()
        return get_object_or_404(queryset, pk=device_id)


class DeviceAuthentication(BaseAuthentication):
    def authenticate(self, request):
        header = request.headers.get("Authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not 40 <= len(token) <= 64 or not token.isascii():
            raise AuthenticationFailed("Invalid device credential.")
        return AnonymousUser(), digest(token)

    def authenticate_header(self, request):
        return "Bearer"


class DeviceAuthenticationSchema(OpenApiAuthenticationExtension):
    target_class = DeviceAuthentication
    name = "homeRoboDeviceToken"

    def get_security_definition(self, auto_schema):
        return {"type": "http", "scheme": "bearer", "description": "Device-specific token."}


class DeviceView(EnabledView):
    authentication_classes = [DeviceAuthentication]
    permission_classes = [AllowAny]

    def device(self, request, device_id):
        # Device-only credentials, never accepted on owner endpoints.
        device = (
            Device.objects.select_for_update().filter(pk=device_id, token_digest=request.auth, enabled=True).first()
        )
        if device is None:
            raise AuthenticationFailed("Invalid device credential.")
        return device


class Devices(OwnerView):
    @extend_schema(responses=DeviceSerializer(many=True))
    def get(self, request):
        devices = Device.objects.filter(owner=request.user).order_by("created_at")
        return Response(DeviceSerializer(devices, many=True).data)

    @extend_schema(
        request=RegisterSerializer, responses={201: RegisterOutput}, description="Returns device_token once."
    )
    @transaction.atomic
    def post(self, request):
        data = RegisterSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        get_user_model().objects.select_for_update().get(pk=request.user.pk)
        if Device.objects.filter(owner=request.user).count() >= MAX_DEVICES:
            return Response({"detail": "Device limit reached."}, status=409)
        token = secrets.token_urlsafe(32)
        device = Device.objects.create(owner=request.user, token_digest=digest(token), **data.validated_data)
        response = Response({**DeviceSerializer(device).data, "device_token": token}, status=201)
        response["Cache-Control"] = "no-store"
        return response


class DeviceDetail(OwnerView):
    @extend_schema(responses=DeviceSerializer)
    def get(self, request, device_id):
        return Response(DeviceSerializer(self.device(request, device_id)).data)

    @extend_schema(responses={204: None})
    @transaction.atomic
    def delete(self, request, device_id):
        # Disable and revoke credentials; retain audit records and request IDs.
        device = self.device(request, device_id, lock=True)
        device.enabled = False
        device.token_digest = digest(secrets.token_urlsafe(32))
        device.save(update_fields=["enabled", "token_digest"])
        device.commands.filter(state__in=[Command.State.QUEUED, Command.State.CLAIMED]).update(
            state=Command.State.EXPIRED, finished_at=timezone.now()
        )
        return Response(status=204)


class Capabilities(OwnerView):
    @extend_schema(request=CapabilitySerializer, responses=DeviceSerializer)
    @transaction.atomic
    def put(self, request, device_id):
        device = self.device(request, device_id, lock=True)
        data = CapabilitySerializer(data=request.data)
        data.is_valid(raise_exception=True)
        if not device.enabled:
            return Response({"detail": "Device disabled."}, status=409)
        device.capabilities = data.validated_data["capabilities"]
        device.save(update_fields=["capabilities"])
        device.commands.filter(state=Command.State.QUEUED).exclude(action__in=device.capabilities).update(
            state=Command.State.EXPIRED, finished_at=timezone.now()
        )
        return Response(DeviceSerializer(device).data)


class Commands(OwnerView):
    @extend_schema(responses=CommandSerializer(many=True))
    @transaction.atomic
    def get(self, request, device_id):
        device = self.device(request, device_id, lock=True)
        refresh_expired(device)
        return Response(CommandSerializer(device.commands.order_by("-created_at")[:100], many=True).data)

    @extend_schema(request=CommandInput, responses={201: CommandSerializer, 200: CommandSerializer})
    @transaction.atomic
    def post(self, request, device_id):
        device = self.device(request, device_id, lock=True)
        data = CommandInput(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        refresh_expired(device)
        existing = device.commands.filter(request_id=values["request_id"]).first()
        if existing:
            if any(getattr(existing, field) != value for field, value in values.items()):
                return Response({"detail": "Request ID already used."}, status=409)
            return Response(CommandSerializer(existing).data)
        if not device.enabled or values["action"] not in device.capabilities:
            return Response({"detail": "Unsupported or disabled capability."}, status=409)
        if device.commands.count() >= MAX_COMMANDS:
            return Response({"detail": "Command history limit reached."}, status=409)
        # One in-flight command per device. No automatic replay.
        if device.commands.filter(state__in=[Command.State.QUEUED, Command.State.CLAIMED]).exists():
            return Response({"detail": "A command is already pending."}, status=409)
        expires_at = timezone.now() + timedelta(milliseconds=values["ttl_ms"])
        command = Command.objects.create(device=device, expires_at=expires_at, **values)
        return Response(CommandSerializer(command).data, status=status.HTTP_201_CREATED)


class Heartbeat(DeviceView):
    @extend_schema(request=None, responses=DeviceSerializer)
    @transaction.atomic
    def post(self, request, device_id):
        device = self.device(request, device_id)
        device.last_seen = timezone.now()
        device.save(update_fields=["last_seen"])
        return Response(DeviceSerializer(device).data)


class Claim(DeviceView):
    @extend_schema(request=None, responses={200: CommandSerializer, 204: None})
    @transaction.atomic
    def post(self, request, device_id):
        device = self.device(request, device_id)
        refresh_expired(device)
        if device.commands.filter(state=Command.State.CLAIMED).exists():
            return Response(status=204)
        command = device.commands.filter(state=Command.State.QUEUED).order_by("created_at").first()
        if command is None:
            return Response(status=204)
        updated = device.commands.filter(
            pk=command.pk, state=Command.State.QUEUED, expires_at__gt=timezone.now()
        ).update(state=Command.State.CLAIMED)
        if not updated:
            return Response(status=204)
        command.refresh_from_db()
        return Response(CommandSerializer(command).data)


class Events(DeviceView):
    @extend_schema(request=EventSerializer, responses=CommandSerializer)
    @transaction.atomic
    def post(self, request, device_id):
        device = self.device(request, device_id)
        data = EventSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        refresh_expired(device)
        command = get_object_or_404(device.commands, pk=data.validated_data["command_id"])
        target = data.validated_data["state"]
        if command.state == target:
            return Response(CommandSerializer(command).data)
        now = timezone.now()
        updated = device.commands.filter(pk=command.pk, state=Command.State.CLAIMED, expires_at__gt=now).update(
            state=target, finished_at=now
        )
        if not updated:
            return Response({"detail": "Command not claimed, expired or already finished."}, status=409)
        command.refresh_from_db()
        return Response(CommandSerializer(command).data)
