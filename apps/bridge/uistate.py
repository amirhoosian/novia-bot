"""Single-active-panel FSM: remember, retire and close the alive inline panel.

``FEATURE_FLAGS["PANEL_LIFECYCLE"]`` is the zero-clutter contract:

1. every **closeable** screen the bot renders (any keyboard carrying a
   ``❌ بستن`` button) is recorded in :class:`~apps.bridge.models.UIState` —
   that row *is* the ``last_active_inline_msg_id`` of the chat's FSM context;
2. a reply-keyboard press deletes the recorded panel before the new
   interface is sent (:func:`retire_active`);
3. starting a workflow deletes the parent menu that offered it
   (:func:`retire_message`, falling back to stripping its buttons on
   platforms that cannot delete — Bale);
4. ``❌ بستن`` answers the press, deletes the message and forgets the row
   (:func:`close_panel`).

Everything here fails soft: a storage or network error must never break the
webhook, so every operation is wrapped and the row is cleared anyway (a
stale id is worse than no id).
"""

from __future__ import annotations

import logging

from config.feature_flags import FEATURE_FLAGS

logger = logging.getLogger(__name__)

#: ``callback_data`` of the universal close button (``user:close``/``adm:close``).
CLOSE_DATA = ("user:close", "adm:close")


def _row(platform: str, chat_id: str):
    """Return the FSM row of a chat, or ``None``.

    Args:
        platform: Platform name.
        chat_id: Chat id.

    Returns:
        The :class:`~apps.bridge.models.UIState` row or ``None``.
    """
    from .models import UIState

    return UIState.objects.filter(platform=platform, chat_id=str(chat_id)).first()


def last_inline(platform: str, chat_id: str) -> str:
    """Return the id of the panel alive in a chat (``""`` when none).

    Args:
        platform: Platform name.
        chat_id: Chat id.

    Returns:
        The stored message id, or an empty string.
    """
    try:
        row = _row(platform, chat_id)
    except Exception:  # pragma: no cover - storage failures fail open
        logger.debug("UIState lookup failed", exc_info=True)
        return ""
    return str(row.last_active_inline_msg_id) if row else ""


def remember(platform: str, chat_id: str, message_id, user_id: str = "") -> None:
    """Record ``message_id`` as the panel alive in a chat.

    Args:
        platform: Platform name.
        chat_id: Chat holding the panel.
        message_id: Message id to remember (ignored when empty/non-numeric).
        user_id: Who opened the panel (informational).
    """
    mid = str(message_id or "").strip()
    if not mid.isdigit():
        return
    from django.db import IntegrityError

    from .models import UIState

    try:
        UIState.objects.update_or_create(
            platform=platform,
            chat_id=str(chat_id),
            defaults={"user_id": str(user_id), "last_active_inline_msg_id": mid},
        )
    except IntegrityError:  # pragma: no cover - concurrent first write
        logger.debug("UIState insert raced; retrying once", exc_info=True)
        try:
            UIState.objects.filter(platform=platform, chat_id=str(chat_id)).update(
                user_id=str(user_id), last_active_inline_msg_id=mid
            )
        except Exception:  # pragma: no cover - never break the caller
            logger.debug("UIState retry failed", exc_info=True)
    except Exception:  # pragma: no cover - storage failures fail open
        logger.debug("Could not remember the active panel", exc_info=True)


def forget(platform: str, chat_id: str, only_if: str = "") -> None:
    """Clear the recorded panel (optionally only when it is ``only_if``).

    Args:
        platform: Platform name.
        chat_id: Chat id.
        only_if: When given, the row is cleared only if it holds this id —
            a newer panel must never be forgotten because an old close
            button was pressed late.
    """
    try:
        from .models import UIState

        queryset = UIState.objects.filter(platform=platform, chat_id=str(chat_id))
        if only_if:
            queryset = queryset.filter(last_active_inline_msg_id=str(only_if))
        queryset.delete()
    except Exception:  # pragma: no cover - storage failures fail open
        logger.debug("Could not forget the active panel", exc_info=True)


def has_close_button(markup: dict | None) -> bool:
    """Whether a rendered markup carries the universal close button.

    This is what makes a screen a *panel*: only closeable screens enter the
    FSM (an AI answer or a receipt is content and must survive the next
    reply-key press).

    Args:
        markup: An ``InlineKeyboardMarkup`` body (or ``None``).

    Returns:
        ``True`` when a ``user:close``/``adm:close`` button is present.
    """
    if not isinstance(markup, dict):
        return False
    for row in markup.get("inline_keyboard") or []:
        for button in row or []:
            data = ""
            if isinstance(button, dict):
                data = str(button.get("callback_data") or "")
            elif isinstance(button, (list, tuple)) and len(button) > 1:
                data = str(button[1])
            if data in CLOSE_DATA:
                return True
    return False


def remember_render(
    platform: str, chat_id: str, message_id, markup: dict | None, user_id: str = ""
) -> None:
    """Remember a rendered screen when it is a closeable panel.

    Called by the render helpers for both branches: a fresh send and an
    edit-in-place (the edited message *is* the panel now).

    Args:
        platform: Platform name.
        chat_id: Chat the screen was rendered in.
        message_id: Id of the sent/edited message.
        markup: The keyboard it carries.
        user_id: Who triggered the render (informational).
    """
    if not FEATURE_FLAGS["PANEL_LIFECYCLE"]:
        return
    if has_close_button(markup):
        remember(platform, chat_id, message_id, user_id=user_id)


def _delete(platform: str, chat_id: str, message_id: str) -> bool:
    """Delete one message; ``False`` when the platform cannot.

    Args:
        platform: Platform name.
        chat_id: Chat holding the message.
        message_id: Message id to delete.

    Returns:
        ``True`` when the platform confirmed the deletion.
    """
    mid = str(message_id or "").strip()
    if not mid.isdigit():
        return False
    try:
        from apps.platforms.registry import get_connector

        get_connector(platform).delete_message(str(chat_id), int(mid))
        return True
    except Exception:  # pragma: no cover - missing API or network hiccup
        logger.debug("Could not delete message %s", mid, exc_info=True)
        return False


def _strip(platform: str, chat_id: str, message_id: str) -> None:
    """Best-effort fallback: strip the buttons instead of deleting.

    Args:
        platform: Platform name.
        chat_id: Chat holding the message.
        message_id: Message whose keyboard is retired.
    """
    from .nav import clear_inline_buttons

    clear_inline_buttons(platform, str(chat_id), str(message_id))


def retire_active(platform: str, chat_id: str, user_id: str = "") -> str:
    """Delete the panel alive in a chat (a reply-keyboard press is coming).

    Args:
        platform: Platform name.
        chat_id: Chat whose panel must go.
        user_id: Who pressed the reply key (recorded for diagnostics).

    Returns:
        The id that was retired (``""`` when nothing was recorded).
    """
    if not FEATURE_FLAGS["PANEL_LIFECYCLE"]:
        return ""
    mid = last_inline(platform, chat_id)
    if not mid:
        return ""
    _delete(platform, chat_id, mid)
    forget(platform, chat_id, only_if=mid)
    logger.debug("Retired panel %s in %s:%s (by %s)", mid, platform, chat_id, user_id)
    return mid


def retire_message(platform: str, chat_id: str, message_id: str) -> str:
    """Retire the menu that initiated a workflow (rule: parent must not linger).

    Deletes the message; platforms that cannot delete (Bale) keep the legacy
    behaviour of stripping its buttons. The FSM row is cleared when it pointed
    at this very message.

    Args:
        platform: Platform name.
        chat_id: Chat holding the menu.
        message_id: The pressed message to retire.

    Returns:
        The retired id (``""`` when there was nothing to retire).
    """
    mid = str(message_id or "").strip()
    if not mid.isdigit():
        return ""
    if not FEATURE_FLAGS["PANEL_LIFECYCLE"]:
        _strip(platform, chat_id, mid)
        return ""
    if not _delete(platform, chat_id, mid):
        _strip(platform, chat_id, mid)
    forget(platform, chat_id, only_if=mid)
    return mid


def close_panel(platform: str, chat_id: str, message_id: str, user_id: str = "") -> str:
    """Run the universal ``❌ بستن`` action (spinner cleared by the caller).

    Deletes the pressed message and forgets the FSM row when it matched.

    Args:
        platform: Platform name.
        chat_id: Chat holding the message.
        message_id: The pressed message.
        user_id: Who pressed close (informational).

    Returns:
        The closed id (``""`` when the press carried no usable message).
    """
    mid = str(message_id or "").strip()
    if not mid.isdigit():
        return ""
    if not _delete(platform, chat_id, mid):
        _strip(platform, chat_id, mid)
    forget(platform, chat_id, only_if=mid)
    logger.debug("Closed panel %s in %s:%s (by %s)", mid, platform, chat_id, user_id)
    return mid


__all__ = [
    "CLOSE_DATA",
    "close_panel",
    "forget",
    "has_close_button",
    "last_inline",
    "remember",
    "remember_render",
    "retire_active",
    "retire_message",
]
