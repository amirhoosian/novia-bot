"""Shared admin permission guards.

Kept separate from :mod:`apps.adminpanel.commands` so that command modules can
import the guard without importing each other (which would be circular).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .services import AdminService

if TYPE_CHECKING:  # pragma: no cover - typing only
    from apps.bridge.commands import CommandHandler

DENIED = "⛔️ شما دسترسی لازم برای این عملیات را ندارید.\nاین بخش فقط برای مدیران فعال است."


def deny(handler: CommandHandler, chat_id: str) -> None:
    """Tell the caller they may not do this.

    Args:
        handler: Command handler used to reply.
        chat_id: Chat to answer in.
    """
    handler.send_message(chat_id, DENIED)


def require(handler: CommandHandler, chat_id: str, user_id: str, perm: str) -> bool:
    """Send a denial message and return ``False`` when the permission is missing.

    Args:
        handler: Command handler used to reply.
        chat_id: Chat to answer in.
        user_id: Who is asking.
        perm: Permission name, e.g. ``users`` or ``stats``.

    Returns:
        ``True`` when the caller holds the permission.
    """
    if AdminService.has_permission(user_id, perm, platform=handler.platform_name):
        return True
    deny(handler, chat_id)
    return False
