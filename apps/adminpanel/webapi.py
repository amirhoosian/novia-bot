"""The authentication and RBAC boundary of ``/api/v1/admin/``.

One rule for the whole surface: **only the owner (SuperAdmin) may call it**.
A sub-admin — however many section permissions they hold — receives an
immediate ``403`` with the shared denial wording, before any handler code
runs, so pricing, gateway, role and balance endpoints cannot be widened from
a permission list.

The request is authenticated exactly like the Mini App does it: Telegram's
signed ``initData`` (header/body/query), re-verified server-side. On top of
that, a global sliding-window limiter enforces the
``api_rate_per_minute`` service quota.
"""

from __future__ import annotations

import logging
import time
from functools import wraps

from rest_framework import status
from rest_framework.response import Response

logger = logging.getLogger(__name__)

#: The Mini App (and therefore the admin API) speaks for Telegram users.
PLATFORM = "telegram"

#: Sliding window length for the throughput limiter (seconds).
WINDOW_SECONDS = 60.0

#: user_id → timestamps of recent calls (per process).
_BUCKETS: dict[str, list[float]] = {}


def reset_rate_limits() -> None:
    """Clear the in-process rate-limit buckets (used by tests)."""
    _BUCKETS.clear()


def rate_limit_ok(user_id: str) -> bool:
    """Record one call and report whether it fits the throughput quota.

    Args:
        user_id: The authenticated caller.

    Returns:
        ``False`` when the caller already spent this minute's allowance.
        An unset/invalid quota fails **open** — a config problem must never
        lock the owner out of their own panel.
    """
    from apps.core.system_config import service_limits

    try:
        limit = int(service_limits().get("api_rate_per_minute") or 0)
    except Exception:  # pragma: no cover - service_limits already guards
        limit = 0
    if limit <= 0:
        return True
    now = time.monotonic()
    hits = [stamp for stamp in _BUCKETS.get(str(user_id), []) if now - stamp < WINDOW_SECONDS]
    if len(hits) >= limit:
        _BUCKETS[str(user_id)] = hits
        return False
    hits.append(now)
    _BUCKETS[str(user_id)] = hits
    return True


def superadmin_required(view):
    """Wrap a DRF function view in auth + owner check + rate limiting.

    The wrapped view receives the authenticated caller id as its **second**
    argument::

        @api_view(["POST"])
        @permission_classes([permissions.AllowAny])
        @superadmin_required
        def admin_something(request, caller): ...

    Returns:
        ``403`` on a bad signature or a non-owner caller, ``429`` when the
        caller exceeds ``api_rate_per_minute``, otherwise the view's own
        response.
    """

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        from apps.adminpanel import rbac
        from apps.bridge.miniapp import MiniAppError

        try:
            from apps.bridge.webapp_views import _authenticate

            caller = str(_authenticate(request))
        except MiniAppError as exc:
            return Response({"ok": False, "error": str(exc)}, status=status.HTTP_403_FORBIDDEN)
        except Exception:  # pragma: no cover - defensive: never 500 on auth
            logger.warning("Admin API auth failed", exc_info=True)
            return Response(
                {"ok": False, "error": "امضای درخواست معتبر نیست."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if not rbac.is_superadmin(caller, PLATFORM):
            return Response({"ok": False, "error": rbac.DENIED}, status=status.HTTP_403_FORBIDDEN)
        if not rate_limit_ok(caller):
            return Response(
                {"ok": False, "error": "درخواست زیاد است؛ لطفاً کمی صبر کنید."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )
        return view(request, caller, *args, **kwargs)

    return wrapper


__all__ = ["PLATFORM", "rate_limit_ok", "reset_rate_limits", "superadmin_required"]
