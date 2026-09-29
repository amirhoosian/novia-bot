"""Admin/permission helpers shared by the command layer.

The full admin hierarchy (roles + per-permission JSON) lives in the
``adminpanel`` app; this module is the thin façade the command handlers use so
that views/handlers never touch admin models directly.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    from apps.bridge.commands import CommandHandler

#: Fallback main admin when the adminpanel app is not migrated yet.
MAIN_ADMIN_FALLBACK = "259162804"

#: Platforms we know how to read an admin id for.
PLATFORMS = ("telegram", "bale")

#: Every permission the bot knows about.
ALL_PERMISSIONS: tuple[str, ...] = (
    "stats",
    "users",
    "wallet",
    "subscription",
    "discount",
    "plans",
    "admins",
    "broadcast",
    "settings",
)


def platform_enabled(platform: str) -> bool:
    """Return whether a platform is switched on.

    Bale is disabled by setting ``BALE_ENABLED=false`` (the code stays in the
    tree so it can be switched back on at any time).

    Args:
        platform: Platform name.

    Returns:
        ``True`` when the platform may serve traffic.
    """
    name = (platform or "").strip().lower()
    raw = os.getenv(f"{name.upper()}_ENABLED", "true")
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def default_platform() -> str:
    """Return the platform the bot is currently running on.

    Returns:
        ``ACTIVE_PLATFORM`` from the environment, defaulting to ``telegram``.
    """
    return os.getenv("ACTIVE_PLATFORM", "telegram").strip().lower() or "telegram"


def main_admin_id(platform: str | None = None) -> str:
    """Return the numeric id of the main admin for a platform.

    Each platform has its own admin id (``TELEGRAM_ADMIN_USER_ID`` and
    ``BALE_ADMIN_USER_ID``); a Telegram id and a Bale id are unrelated, so
    reading the wrong one would leave the bot with no admin at all.

    Args:
        platform: Platform name; defaults to :func:`default_platform`.

    Returns:
        The configured admin id, falling back to the documented default.
    """
    name = (platform or default_platform()).strip().lower()
    if name not in PLATFORMS:
        name = default_platform()
    value = os.getenv(f"{name.upper()}_ADMIN_USER_ID", "").strip()
    return value or MAIN_ADMIN_FALLBACK


def is_main_admin(user_id: str, platform: str | None = None) -> bool:
    """Return whether ``user_id`` is the main admin on a platform.

    Args:
        user_id: Caller id.
        platform: Platform name; defaults to :func:`default_platform`.

    Returns:
        ``True`` when the id matches that platform's configured admin.
    """
    return str(user_id).strip() == main_admin_id(platform)


def has_permission(user_id: str, permission: str, platform: str | None = None) -> bool:
    """Check whether a user may perform ``permission``.

    Args:
        user_id: Platform user id of the caller.
        permission: Permission key, e.g. ``wallet`` (see :data:`ALL_PERMISSIONS`).
        platform: Platform name; defaults to :func:`default_platform`.

    Returns:
        ``True`` when the user is the main admin or a sub-admin holding the
        permission. Non-admins always get ``False``.
    """
    try:
        from apps.adminpanel.services import AdminService

        return AdminService.has_permission(
            user_id=user_id, permission=permission, platform=platform
        )
    except Exception:  # pragma: no cover - adminpanel not ready/migrated
        return is_main_admin(user_id, platform)


def is_admin(user_id: str) -> bool:
    """Return whether the user is any kind of admin (main or sub)."""
    return has_permission(user_id, "stats")


def ensure_permission(
    handler: CommandHandler,
    chat_id: str,
    user_id: str,
    permission: str,
) -> bool:
    """Send a Persian denial message when the caller lacks ``permission``.

    Args:
        handler: Command handler used to reply.
        chat_id: Target chat.
        user_id: Caller id.
        permission: Required permission key.

    Returns:
        ``True`` when the caller may proceed (nothing is sent in that case).
    """
    if has_permission(user_id, permission):
        return True
    handler.send_message(
        chat_id,
        "⛔️ شما دسترسی لازم برای این عملیات را ندارید.\n" "این بخش فقط برای مدیران فعال است.",
    )
    return False
