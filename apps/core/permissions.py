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


def main_admin_id() -> str:
    """Return the numeric id of the main admin.

    Returns:
        The id from ``BALE_ADMIN_USER_ID`` (falls back to the documented default).
    """
    return os.getenv("BALE_ADMIN_USER_ID", MAIN_ADMIN_FALLBACK).strip() or MAIN_ADMIN_FALLBACK


def is_main_admin(user_id: str) -> bool:
    """Return whether ``user_id`` is the main admin."""
    return str(user_id).strip() == main_admin_id()


def has_permission(user_id: str, permission: str) -> bool:
    """Check whether a user may perform ``permission``.

    Args:
        user_id: Platform user id of the caller.
        permission: Permission key, e.g. ``wallet`` (see :data:`ALL_PERMISSIONS`).

    Returns:
        ``True`` when the user is the main admin or a sub-admin holding the
        permission. Non-admins always get ``False``.
    """
    try:
        from apps.adminpanel.services import AdminService

        return AdminService.has_permission(user_id=user_id, permission=permission)
    except Exception:  # pragma: no cover - adminpanel not ready/migrated
        return is_main_admin(user_id)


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
