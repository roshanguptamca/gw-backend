"""Idempotency for assessment submissions without persisting request secrets."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from functools import wraps

from django.conf import settings
from django.db import transaction

from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.response import Response

from apps.securewise.models import SecureWiseAssessmentIdempotency
from apps.securewise.permissions import WRITE_ROLES, _membership


class IdempotencyConflict(APIException):
    status_code = 409
    default_detail = "This idempotency key was already used for a different request."
    default_code = "idempotency_conflict"


def _digest(value: bytes) -> str:
    return hmac.new(settings.SECRET_KEY.encode(), value, hashlib.sha256).hexdigest()


def idempotent_assessment(*, public_check: bool = False):
    def decorate(view):
        @wraps(view)
        def wrapped(self, request, *args, **kwargs):
            key = request.headers.get("Idempotency-Key", "")
            if not key:
                return view(self, request, *args, **kwargs)
            if not re.fullmatch(r"[A-Za-z0-9._-]{16,128}", key):
                raise ValidationError({"detail": "Invalid assessment idempotency key."})
            bound_user = re.match(r"^u([0-9]+)\.", key)
            if bound_user and bound_user.group(1) != str(request.user.pk):
                raise PermissionDenied("The assessment retry belongs to a different session.")
            try:
                payload = json.dumps(request.data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            except (TypeError, ValueError):
                raise ValidationError({"detail": "Assessment requests must contain valid JSON."}) from None
            fingerprint = _digest(payload.encode("utf-8"))
            scope = request.path
            if len(scope) > 255:
                raise ValidationError({"detail": "Assessment request path is too long."})
            with transaction.atomic():
                record, created = SecureWiseAssessmentIdempotency.objects.get_or_create(
                    user=request.user,
                    scope=scope,
                    key_digest=_digest(key.encode("utf-8")),
                    defaults={"request_digest": fingerprint},
                )
                if not created:
                    record = SecureWiseAssessmentIdempotency.objects.select_for_update().get(pk=record.pk)
                    if not hmac.compare_digest(record.request_digest, fingerprint):
                        raise IdempotencyConflict()
                    resource = self.get_queryset().filter(pk=record.resource_id).first()
                    if resource is None or record.response_status is None:
                        raise IdempotencyConflict("The prior assessment is no longer available.")
                    membership = _membership(request.user, resource.organization)
                    if membership is None or membership.role not in WRITE_ROLES:
                        raise PermissionDenied("You do not have permission to submit assessments.")
                    if public_check:
                        data = {"id": str(resource.id), "status": resource.status, "target_url": resource.target_url}
                    else:
                        data = self.get_serializer(resource).data
                    return Response(data, status=record.response_status)
                response = view(self, request, *args, **kwargs)
                if not 200 <= response.status_code < 300:
                    record.delete()
                    return response
                resource_id = response.data.get("id") if isinstance(response.data, dict) else None
                if not resource_id:
                    raise RuntimeError("Successful assessment submission did not return an ID.")
                record.resource_id = str(resource_id)
                record.response_status = response.status_code
                record.save(update_fields=("resource_id", "response_status"))
                return response

        return wrapped

    return decorate
