"""Owner-only log-channel configuration under ``/api/v1/admin/config/logs/``.

Same contract as the rest of the super-admin surface: stamped ``initData``
signature, owner check before any handler code (a sub-admin gets ``403``),
throughput limiter, and a **mandatory ``reason``** on the mutation, which is
written into the immutable audit log.
"""

from __future__ import annotations

from rest_framework import permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from apps.adminpanel.webapi import superadmin_required

PLATFORM = "telegram"


def _bad(error: str) -> Response:
    """Return the shared ``400`` body."""
    return Response({"ok": False, "error": str(error)}, status=status.HTTP_400_BAD_REQUEST)


def _ok(**payload) -> Response:
    """Return the shared ``200`` body."""
    return Response({"ok": True, **payload})


@api_view(["GET", "POST"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_config_logs(request, caller):
    """Read (GET) or update (POST) the log-channel configuration.

    The POST accepts any subset of ``enabled`` / ``channel_id``; untouched
    keys keep their previous value (or the environment fallback when no row
    exists yet).
    """
    from apps.core.system_config import ConfigError
    from apps.logs import channel

    if request.method == "GET":
        return _ok(log_channel=channel.settings())

    body = request.data or {}
    reason = str(body.get("reason", ""))
    if not reason.strip():
        return _bad("دلیل عملیات الزامی است.")
    values = {key: body[key] for key in ("enabled", "channel_id") if key in body}
    if not values:
        return _bad("تنظیمی ارسال نشده است.")
    try:
        merged = channel.set_settings(values, updated_by=caller)
    except ConfigError as exc:
        return _bad(str(exc))

    from apps.adminpanel.restrictions import audit

    audit(
        notify=True,
        admin_id=caller,
        platform=PLATFORM,
        action="logs_cfg",
        target_id="log_channel",
        reason=reason[:255],
        detail={
            "enabled": bool(merged.get("enabled")),
            "channel_id": str(merged.get("channel_id") or ""),
        },
    )
    return _ok(log_channel=merged)


__all__ = ["admin_config_logs"]
