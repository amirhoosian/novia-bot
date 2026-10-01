"""Inline button callbacks of the support flow (``sup:``).

Shapes of ``callback_data``:

``sup:reply:<id>`` / ``sup:close:<id>``
    Staff actions on a ticket (they are gated on the ``tickets`` permission).
``sup:view:<id>``
    Open one ticket — any ticket for staff, only their own for a user.
``sup:list``
    Back to the caller's ticket list.
"""

from __future__ import annotations

from config.feature_flags import FEATURE_FLAGS

from .commands import handle_support_callback

#: Prefix this module owns.
SUP_PREFIX = "sup:"


def handle_callback(
    *,
    platform: str,
    callback_data: str,
    callback_query_id: str,
    user_id: str,
    chat_id: str,
    message_id: str = "",
) -> None:
    """Forward a ``sup:`` press to :func:`apps.support.commands.handle_support_callback`.

    Args:
        platform: Platform name.
        callback_data: The pressed ``callback_data``.
        callback_query_id: Id used to acknowledge the press.
        user_id: Who pressed.
        chat_id: Chat the button belongs to.
        message_id: Message carrying the button, when known.
    """
    if not FEATURE_FLAGS["SUPPORT"]:
        return
    handle_support_callback(
        platform=platform,
        callback_data=callback_data,
        callback_query_id=callback_query_id,
        user_id=user_id,
        chat_id=chat_id,
        message_id=message_id,
    )


def register() -> None:
    """Register the support callbacks (idempotent)."""
    from apps.bridge.callbacks import register_callback

    register_callback(SUP_PREFIX, handle_callback)


register()


__all__ = ["SUP_PREFIX", "handle_callback", "register"]
