"""The WebApp admin JSON API — a thin adapter over the shared admin services.

Every endpoint authenticates the Telegram ``initData``, resolves the caller
through :class:`apps.adminpanel.auth.AdminAuth`, checks the permission and
delegates to :mod:`apps.adminpanel.domain`. The Telegram bot panel calls the
exact same services, so both interfaces execute identical logic and produce
identical audit records.

The permission list is returned by ``/permissions/`` so the frontend can
hide what the caller may not do — hiding is UX only; every endpoint below
re-checks server-side.
"""

from __future__ import annotations

import logging

from rest_framework import permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from apps.adminpanel.auth import ADMIN_PERMISSIONS, AdminAuth, AuthorizationError
from apps.adminpanel.domain import AdminError, AdminService
from apps.bridge.miniapp import MiniAppError
from apps.bridge.webapp_views import PLATFORM, _authenticate, _rejected

logger = logging.getLogger(__name__)


def _identity(request):
    """Return ``(identity, None)`` or ``(None, error_response)``.

    Args:
        request: Incoming DRF request.

    Returns:
        A tuple of the resolved identity and an optional error response.
    """
    try:
        user_id = _authenticate(request)
    except MiniAppError as exc:
        return None, _rejected(str(exc))
    identity = AdminAuth.resolve(user_id=user_id, platform=PLATFORM)
    if not identity.is_staff:
        return None, _rejected("دسترسی مدیریتی لازم است.")
    return identity, None


def _bad(error: str) -> Response:
    """Return the shared ``400`` body."""
    return Response({"ok": False, "error": str(error)}, status=status.HTTP_400_BAD_REQUEST)


def _forbidden(error: str) -> Response:
    """Return the shared ``403`` body."""
    return Response({"ok": False, "error": str(error)}, status=status.HTTP_403_FORBIDDEN)


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
def webapp_admin_permissions(request):
    """Return the caller's role and granted permissions.

    Returns:
        ``200`` with ``role``, ``permissions`` and the label catalog, so the
        frontend renders only the authorized sections.
    """
    identity, error = _identity(request)
    if error is not None:
        return error
    return Response(
        {
            "ok": True,
            "role": identity.role,
            "is_owner": identity.is_owner,
            "is_admin": identity.is_admin,
            "permissions": (
                sorted(identity.permissions) if not identity.is_owner else list(ADMIN_PERMISSIONS)
            ),
            "catalog": [
                {"key": key, "label": label[0], "description": label[1]}
                for key, label in ADMIN_PERMISSIONS.items()
            ],
        }
    )


@api_view(["GET", "POST"])
@permission_classes([permissions.AllowAny])
def webapp_admin_users(request):
    """Search users (``?q=``) or list recent ones.

    Returns:
        ``200`` with a list of ``{user_id, name, username, role, is_banned}``.
    """
    identity, error = _identity(request)
    if error is not None:
        return error
    if not identity.can("users.view"):
        return _forbidden("⛔️ شما دسترسی مشاهده کاربران را ندارید.")

    query = ""
    if request.method == "POST":
        query = str((request.data or {}).get("q") or "")
    else:
        query = str(request.query_params.get("q") or "")
    users = AdminService.search_users(query=query, platform=PLATFORM, limit=20)
    return Response({"ok": True, "users": users})


@api_view(["GET", "POST"])
@permission_classes([permissions.AllowAny])
def webapp_admin_user(request, user_id: str):
    """Return the management profile of one user.

    Args:
        request: Incoming DRF request.
        user_id: Target user id (path parameter).

    Returns:
        ``200`` with the profile, ``404`` when unknown.
    """
    identity, error = _identity(request)
    if error is not None:
        return error
    if not identity.can("users.view"):
        return _forbidden("⛔️ شما دسترسی مشاهده کاربران را ندارید.")
    try:
        snap = AdminService.snapshot(user_id=user_id, platform=PLATFORM)
    except AdminError as exc:
        return Response({"ok": False, "error": str(exc)}, status=status.HTTP_404_NOT_FOUND)
    return Response(
        {
            "ok": True,
            "user": {
                "user_id": snap.user_id,
                "name": snap.name,
                "username": snap.username,
                "role": snap.role,
                "is_banned": snap.is_banned,
                "balance": snap.balance,
                "total_paid": snap.total_paid,
                "purchase_count": snap.purchase_count,
                "tx_count": snap.tx_count,
                "file_count": snap.file_count,
                "first_seen_at": snap.first_seen_at,
                "last_seen_at": snap.last_seen_at,
                "subscription": snap.subscription,
            },
        }
    )


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
def webapp_admin_wallet(request):
    """Adjust a user's balance.

    Body: ``{"user_id": "123", "amount": 50000, "reason": "..."}``.

    Returns:
        ``200`` with the resulting balance, ``400``/``403`` on rejection.
    """
    identity, error = _identity(request)
    if error is not None:
        return error
    body = request.data or {}
    target = str(body.get("user_id") or "").strip()
    reason = str(body.get("reason") or "").strip()
    try:
        amount = int(body.get("amount") or 0)
    except (TypeError, ValueError):
        return _bad("مبلغ باید عدد باشد.")
    if not target:
        return _bad("شناسه کاربر الزامی است.")
    try:
        balance = AdminService.adjust_balance(
            actor=identity, user_id=target, amount=amount, reason=reason
        )
    except AuthorizationError as exc:
        return _forbidden(str(exc))
    except AdminError as exc:
        return _bad(str(exc))
    return Response({"ok": True, "balance": balance})


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
def webapp_admin_ban(request):
    """Block or unblock a user.

    Body: ``{"user_id": "123", "banned": true, "reason": "..."}``.

    Returns:
        ``200`` on success, ``400``/``403`` on rejection.
    """
    identity, error = _identity(request)
    if error is not None:
        return error
    body = request.data or {}
    target = str(body.get("user_id") or "").strip()
    reason = str(body.get("reason") or "").strip()
    if not target:
        return _bad("شناسه کاربر الزامی است.")
    try:
        AdminService.set_ban(
            actor=identity, user_id=target, banned=bool(body.get("banned")), reason=reason
        )
    except AuthorizationError as exc:
        return _forbidden(str(exc))
    except AdminError as exc:
        return _bad(str(exc))
    return Response({"ok": True})


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
def webapp_admin_special(request):
    """Grant or revoke special (premium) status.

    Body: ``{"user_id": "123", "special": true, "reason": "..."}``.

    Returns:
        ``200`` on success, ``400``/``403`` on rejection.
    """
    identity, error = _identity(request)
    if error is not None:
        return error
    body = request.data or {}
    target = str(body.get("user_id") or "").strip()
    reason = str(body.get("reason") or "").strip()
    if not target:
        return _bad("شناسه کاربر الزامی است.")
    try:
        AdminService.set_special(
            actor=identity, user_id=target, special=bool(body.get("special")), reason=reason
        )
    except AuthorizationError as exc:
        return _forbidden(str(exc))
    except AdminError as exc:
        return _bad(str(exc))
    return Response({"ok": True})


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
def webapp_admin_stats(request):
    """Return the headline operational statistics.

    Returns:
        ``200`` with the stats snapshot, ``403`` without permission.
    """
    identity, error = _identity(request)
    if error is not None:
        return error
    if not identity.can("statistics.view"):
        return _forbidden("⛔️ شما دسترسی مشاهده آمار را ندارید.")
    s = AdminService.stats(platform=PLATFORM)
    return Response(
        {
            "ok": True,
            "stats": {
                "total_users": s.total_users,
                "active_24h": s.active_24h,
                "new_week": s.new_week,
                "banned": s.banned,
                "premium": s.premium,
                "balance_total": s.balance_total,
                "tx_total": s.tx_total,
                "payments_approved": s.payments_approved,
                "revenue": s.revenue,
                "files_total": s.files_total,
            },
            "top_tools": [
                {"action": a, "count": n}
                for a, n in AdminService.top_tools(platform=PLATFORM, limit=5)
            ],
        }
    )
