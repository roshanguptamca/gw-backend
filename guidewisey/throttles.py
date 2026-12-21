"""Separate authenticated SecureWise reads from the shared user quota."""

from rest_framework.throttling import UserRateThrottle


def _is_securewise_read(request):
    return (
        request.method in {"GET", "HEAD"}
        and request.path_info.startswith("/api/securewise/")
        and request.user is not None
        and request.user.is_authenticated
    )


class GuideWiseyUserRateThrottle(UserRateThrottle):
    """Preserve the existing user cache scope for all other requests."""

    def allow_request(self, request, view):
        if _is_securewise_read(request):
            return True
        return super().allow_request(request, view)


class SecureWiseReadRateThrottle(UserRateThrottle):
    """Constrain authenticated SecureWise reads in their own daily bucket."""

    scope = "securewise_read"

    def allow_request(self, request, view):
        if not _is_securewise_read(request):
            return True
        return super().allow_request(request, view)
