"""``/api/v1/admin/settings/`` — the WebApp mirror of the owner's switches.

Every switch the Telegram panel can flip is reachable here too, and both
surfaces write to the **same** :mod:`apps.core.bot_settings` store, so the
WebApp dashboard and the inline panel can never disagree. Each mutation is
audited exactly like its panel twin.
"""

from __future__ import annotations

from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from apps.adminpanel.webapi import superadmin_required

PLATFORM = "telegram"

#: Switches the WebApp may read and write (the panel's owner-only rows).
MANAGED_KEYS: tuple[str, ...] = (
    "AI_ENABLED",
    "FILE_TOOLS_ENABLED",
    "PAYMENTS_ENABLED",
    "routing_to_specific_admins",
    "mandatory_channel_subscribe",
)


def _ok(**payload) -> Response:
    """Return the shared ``200`` body."""
    return Response({"ok": True, **payload})


def _bad(error: str) -> Response:
    """Return the shared ``400`` body."""
    return Response({"ok": False, "error": str(error)}, status=status.HTTP_400_BAD_REQUEST)


def current() -> dict:
    """Return every managed switch with its live state.

    Returns:
        A mapping of switch name → ``{"on": bool, "value": str}``, plus the
        configured official channel and the global bot state.
    """
    from apps.core import bot_settings

    data: dict[str, object] = {}
    for key in MANAGED_KEYS:
        data[key] = {
            "on": bot_settings.is_on(key),
            "value": bot_settings.get(key),
        }
    data["BOT_ENABLED"] = {
        "on": bot_settings.bot_enabled(),
        "value": "on" if bot_settings.bot_enabled() else "off",
    }
    data["mandatory_channel_username"] = {
        "on": bool(bot_settings.get(bot_settings.CHANNEL_KEY)),
        "value": bot_settings.get(bot_settings.CHANNEL_KEY),
    }
    return data


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_settings(request, caller):
    """Return every managed switch (the WebApp mirror of the panel state)."""
    return _ok(settings=current())


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_settings_update(request, caller):
    """Flip one managed switch or set the official channel.

    The body is ``{"key": <switch>, "value": "on"|"off"|"<channel ref>"}``.
    The global bot kill switch is deliberately **not** writable here: parking
    the whole bot from a browser tab is too easy to do by accident, so it stays
    on the owner-only panel button.
    """
    from apps.core import bot_settings

    body = request.data or {}
    key = str(body.get("key", "")).strip()
    value = str(body.get("value", "")).strip()

    if key == "mandatory_channel_username":
        bot_settings.set_value(bot_settings.CHANNEL_KEY, value, updated_by=caller)
        _audit(caller, "join_channel", f"کانال رسمی = {value}")
        return _ok(settings=current())

    if key not in MANAGED_KEYS:
        return _bad("کلید تنظیمات نامعتبر است.")
    if value.lower() not in {"on", "off"}:
        return _bad("مقدار باید on یا off باشد.")

    bot_settings.set_value(key, value, updated_by=caller)
    _audit(caller, key, f"{key} → {value}")
    return _ok(settings=current())


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_broadcast_send(request, caller):
    """Send a broadcast from the WebApp (same service as the panel)."""
    from .broadcast import broadcast

    body = request.data or {}
    text = str(body.get("text", "")).strip()
    if not text:
        return _bad("متن پیام خالی است.")
    sent, failed = broadcast(platform=PLATFORM, text=text, admin_id=caller)
    return _ok(sent=sent, failed=failed)


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_history_purge(request, caller):
    """Purge one user's chat history (the admin bulk-cleanup).

    This is the **only** path that deletes stored history: the per-message
    ``🗑️ حذف از صفحه`` button in the bot only removes the chat message.
    """
    from apps.bridge.history import purge_user_history

    body = request.data or {}
    target = str(body.get("user_id", "")).strip()
    if not target:
        return _bad("شناسه کاربر لازم است.")
    deleted = purge_user_history(user_id=target, platform=PLATFORM)
    _audit(caller, "history_purge", f"پاک‌سازی تاریخچه کاربر {target} ({deleted} پیام)")
    return _ok(deleted=deleted)


def _audit(caller: str, action: str, reason: str) -> None:
    """Record one WebApp admin action (best effort).

    Args:
        caller: The authenticated admin id.
        action: Machine action name.
        reason: Human-readable reason stored with the row.
    """
    try:
        from apps.adminpanel.restrictions import audit

        audit(
            notify=True,
            admin_id=str(caller or "-"),
            platform=PLATFORM,
            action=action[:20],
            target_id="-",
            reason=reason[:200],
            detail={"at": str(timezone.now())[:19]},
        )
    except Exception:  # pragma: no cover - auditing must never break a mutation
        pass


__all__ = [
    "MANAGED_KEYS",
    "admin_broadcast_send",
    "admin_history_purge",
    "admin_settings",
    "admin_settings_update",
    "current",
]
