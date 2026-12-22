"""Restricted workflow control-plane endpoint."""

import hashlib
import re
import secrets
from datetime import timedelta
from uuid import UUID

from django.db import IntegrityError, transaction
from django.utils import timezone

from rest_framework import permissions
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.securewise.models import SecureWiseLifecycleOIDCUse, SecureWiseLifecycleOperation
from apps.securewise.services.lifecycle_identity import (
    LifecycleAuthenticationError,
    LifecycleIdentityUnavailable,
    verify_workflow_token,
)
from apps.securewise.services.worker_lifecycle import LifecycleBlocked, _lock_state, begin_deployment, finish_deployment


class WorkerLifecycleWorkflowView(APIView):
    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        authorization = request.headers.get("Authorization", "")
        if not authorization.startswith("Bearer "):
            return self._response({"detail": "Invalid workflow identity."}, 401)
        try:
            identity = verify_workflow_token(authorization[7:])
        except LifecycleAuthenticationError:
            return self._response({"detail": "Invalid workflow identity."}, 401)
        except LifecycleIdentityUnavailable:
            return self._response({"detail": "Workflow identity verification is unavailable."}, 503)

        with transaction.atomic():
            SecureWiseLifecycleOIDCUse.objects.filter(expires_at__lte=timezone.now() - timedelta(days=1)).delete()
            try:
                with transaction.atomic():
                    SecureWiseLifecycleOIDCUse.objects.create(
                        digest=hashlib.sha256(identity.jti.encode("utf-8")).hexdigest(),
                        expires_at=identity.expires_at,
                    )
            except IntegrityError:
                return self._response({"detail": "Workflow identity was already used."}, 409)

            if identity.expires_at <= timezone.now():
                return self._response({"detail": "Invalid workflow identity."}, 401)
            try:
                with transaction.atomic():
                    result = self._perform(request.data, identity)
            except (LifecycleBlocked, ValueError):
                return self._response({"detail": "Lifecycle operation is not permitted."}, 409)
            return self._response(result, 200)

    @staticmethod
    def _response(data, status):
        response = Response(data, status=status)
        response["Cache-Control"] = "no-store"
        return response

    @staticmethod
    def _perform(data, identity):
        if not isinstance(data, dict):
            raise ValueError("Invalid request.")
        action = data.get("action")
        if action == "status" and set(data) == {"action"}:
            lease, lifecycle = _lock_state()
            return {
                "state": lifecycle.state,
                "instance_id": lifecycle.instance_id,
                "maintenance_mode": lease.maintenance_mode,
                "deployment_active": bool(lifecycle.deployment_token),
            }
        if action == "begin_deployment" and set(data) == {"action", "instance_id"}:
            instance_id = data["instance_id"]
            if not isinstance(instance_id, str) or not re.fullmatch(r"i-[0-9a-f]{8}(?:[0-9a-f]{9})?", instance_id):
                raise ValueError("Invalid instance.")
            token = begin_deployment(instance_id)
            operation = SecureWiseLifecycleOperation.objects.create(
                kind="deployment",
                state="active",
                instance_id=instance_id,
                workflow_run_id=identity.run_id,
                workflow_run_attempt=identity.run_attempt,
                fencing_token=token,
            )
            return {"operation_id": str(operation.id), "fencing_token": token}
        if action == "finish_deployment" and set(data) == {"action", "operation_id", "fencing_token"}:
            if (
                not isinstance(data["operation_id"], str)
                or not isinstance(data["fencing_token"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", data["fencing_token"])
            ):
                raise ValueError("Invalid operation.")
            operation_id = UUID(data["operation_id"])
            _lock_state()
            operation = SecureWiseLifecycleOperation.objects.select_for_update().filter(pk=operation_id).first()
            if (
                operation is None
                or operation.kind != "deployment"
                or operation.state != "active"
                or operation.workflow_run_id != identity.run_id
                or operation.workflow_run_attempt != identity.run_attempt
                or not secrets.compare_digest(operation.fencing_token, data["fencing_token"])
            ):
                raise LifecycleBlocked("Deployment operation ownership could not be verified.")
            finish_deployment(operation.instance_id, data["fencing_token"])
            operation.state = "completed"
            operation.save(update_fields=("state", "updated_at"))
            return {"operation_id": str(operation.id), "state": operation.state}
        raise ValueError("Invalid request.")
