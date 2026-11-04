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

from rest_framework import permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from apps.adminpanel.auth import ADMIN_PERMISSIONS, AdminAuth, AuthorizationError
from apps.adminpanel.domain import AdminError, AdminService
from apps.bridge.miniapp import MiniAppError
from apps.bridge.webapp_views import PLATFORM, _authenticate, _rejected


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
    """List the most recent users, or search when ``?q=`` (or ``q``) is set.

    An empty query is "show me users", not "nothing matched": the WebApp users
    tab opens without a query and must not come back empty.

    Returns:
        ``200`` with a list of ``{user_id, name, username, role, is_banned}``.
    """
    identity, error = _identity(request)
    if error is not None:
        return error
    if not identity.can("users.view"):
        return _forbidden("⛔️ شما دسترسی مشاهده کاربران را ندارید.")

    if request.method == "POST":
        query = str((request.data or {}).get("q") or "")
    else:
        query = str(request.query_params.get("q") or "")
    if query.strip():
        users = AdminService.search_users(query=query, platform=PLATFORM, limit=20)
    else:
        users = AdminService.recent_users(platform=PLATFORM, limit=20)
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
    """Grant or revoke Special User designation (admin-managed, independent of subscriptions).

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
        AdminService.set_special_designation(
            actor=identity, user_id=target, special=bool(body.get("special")), reason=reason
        )
    except AuthorizationError as exc:
        return _forbidden(str(exc))
    except AdminError as exc:
        return _bad(str(exc))
    return Response({"ok": True})


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
def webapp_admin_special_ai(request):
    """Enable or disable Special User AI access with allowance and expiry.

    Body: ``{"user_id": "123", "enabled": true, "allowance": 100000, "expires_in_days": 30, "reason": "..."}``.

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
        AdminService.set_special_ai(
            actor=identity,
            user_id=target,
            enabled=bool(body.get("enabled")),
            allowance=int(body.get("allowance", 0)),
            expires_in_days=body.get("expires_in_days"),
            reason=reason,
        )
    except AuthorizationError as exc:
        return _forbidden(str(exc))
    except AdminError as exc:
        return _bad(str(exc))
    return Response({"ok": True})


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
def webapp_admin_special_file(request):
    """Enable or disable Special User elevated file access with expiry.

    Body: ``{"user_id": "123", "enabled": true, "expires_in_days": 30, "reason": "..."}``.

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
        AdminService.set_special_file_access(
            actor=identity,
            user_id=target,
            enabled=bool(body.get("enabled")),
            expires_in_days=body.get("expires_in_days"),
            reason=reason,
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
            "top_tools": (
                [
                    {"action": a, "count": n}
                    for a, n in AdminService.top_tools(platform=PLATFORM, limit=5)
                ]
                if identity.can("tools.history")
                else []
            ),
        }
    )


@api_view(["GET", "POST"])
@permission_classes([permissions.AllowAny])
def webapp_admin_sales(request):
    """Read or flip the global sales window (``sales.manage``).

    ``GET`` answers ``{"open": bool}``; ``POST`` takes
    ``{"open": true, "reason": "..."}``. The switch, the audit row and the
    owner alert all come from
    :meth:`apps.adminpanel.domain.AdminService.set_sales`, so the WebApp and
    the Telegram ``/admin_sales`` command behave identically.

    Returns:
        ``200`` with the resulting state, ``403`` without the permission.
    """
    identity, error = _identity(request)
    if error is not None:
        return error
    if not identity.can("sales.manage"):
        return _forbidden("⛔️ کنترل فروش فقط برای مدیر اصلی (مالک) است.")
    from apps.core import bot_settings

    if request.method == "GET":
        return Response({"ok": True, "open": bot_settings.sales_open()})

    body = request.data or {}
    open_ = bool(body.get("open"))
    reason = str(body.get("reason") or "").strip()
    try:
        state = AdminService.set_sales(actor=identity, open_=open_, reason=reason)
    except AuthorizationError as exc:
        return _forbidden(str(exc))
    except AdminError as exc:
        return _bad(str(exc))
    return Response({"ok": True, "open": state})


#: Shared denial for the admin-management endpoints (owner only).
_ADMINS_DENIED = "⛔️ مدیریت ادمین‌ها فقط برای مدیر اصلی (مالک) ربات است."


def _admins_gate(identity):
    """Return the ``403`` body when the caller may not manage admins."""
    if not identity.can("admins.manage"):
        return _forbidden(_ADMINS_DENIED)
    return None


@api_view(["GET", "POST"])
@permission_classes([permissions.AllowAny])
def webapp_admin_admins(request):
    """List the admins, or add an existing user as an admin (owner only).

    ``GET`` answers the roster; ``POST`` takes
    ``{"user_id": "123", "permissions": [...], "reason": "..."}``. Both the
    gate here and :class:`apps.adminpanel.domain.AdminService` check
    ``admins.manage`` server-side, so bypassing the UI changes nothing.

    Returns:
        ``200`` with the roster / the stored row, ``400``/``403`` on rejection.
    """
    identity, error = _identity(request)
    if error is not None:
        return error
    denied = _admins_gate(identity)
    if denied is not None:
        return denied

    if request.method == "GET":
        try:
            rows = AdminService.list_admins(actor=identity)
        except AuthorizationError as exc:
            return _forbidden(str(exc))
        return Response({"ok": True, "admins": rows})

    body = request.data or {}
    target = str(body.get("user_id") or "").strip()
    permissions = body.get("permissions") or []
    reason = str(body.get("reason") or "").strip()
    if not target:
        return _bad("شناسه کاربر الزامی است.")
    try:
        row = AdminService.add_admin(
            actor=identity, user_id=target, permissions=permissions, reason=reason
        )
    except AuthorizationError as exc:
        return _forbidden(str(exc))
    except AdminError as exc:
        return _bad(str(exc))
    return Response({"ok": True, "admin": row})


@api_view(["GET", "POST"])
@permission_classes([permissions.AllowAny])
def webapp_admin_admin_detail(request, user_id: str):
    """Retrieve, remove, or replace permissions of an admin (owner only).

    ``GET`` answers the admin row; ``POST`` takes
    ``{"action": "remove"}`` or ``{"action": "permissions", "permissions": [...], "reason": "..."}``.
    Both the gate here and :class:`apps.adminpanel.domain.AdminService` check
    ``admins.manage`` server-side, so bypassing the UI changes nothing.

    Returns:
        ``200`` with the admin row / permissions list, ``404``/``400``/``403`` on rejection.
    """
    identity, error = _identity(request)
    if error is not None:
        return error
    denied = _admins_gate(identity)
    if denied is not None:
        return denied

    if request.method == "GET":
        try:
            row = AdminService.get_admin_detail(actor=identity, user_id=user_id)
        except AuthorizationError as exc:
            return _forbidden(str(exc))
        except AdminError as exc:
            return Response({"ok": False, "error": str(exc)}, status=status.HTTP_404_NOT_FOUND)
        return Response({"ok": True, "admin": row})

    body = request.data or {}
    action = str(body.get("action") or "").strip()
    reason = str(body.get("reason") or "").strip()
    try:
        if action == "remove":
            row = AdminService.remove_admin(actor=identity, user_id=user_id, reason=reason)
            return Response({"ok": True, "admin": row})
        if action == "permissions":
            stored = AdminService.set_admin_permissions(
                actor=identity,
                user_id=user_id,
                permissions=body.get("permissions") or [],
                reason=reason,
            )
            return Response({"ok": True, "permissions": stored})
    except AuthorizationError as exc:
        return _forbidden(str(exc))
    except AdminError as exc:
        return _bad(str(exc))
    return _bad("عملیات نامعتبر است.")
