"""Bot-side view of the WebApp chat history (``🔄 همگام‌سازی و مشاهده تاریخچه``).

The WebApp writes every conversation to ``chat_messages``; this module renders
that same data back inside Telegram so the two surfaces never disagree.

Zero-clutter rules honoured here:

* the history is rendered as a **collapsible block** (one message) instead of a
  wall of messages — one button press opens or hides it;
* the preview message is auto-deleted after :data:`PREVIEW_TTL_SECONDS` so an
  unclosed preview cannot litter the chat. **Only the message is deleted** —
  the rows in ``chat_messages`` are never touched;
* ``🗑️ حذف از صفحه`` removes the preview on demand, again without touching the
  database.
"""

from __future__ import annotations

import logging
from threading import Timer

logger = logging.getLogger(__name__)

#: Label of the sync/history entry added to the account screen.
HISTORY_LABEL = "🔄 همگام‌سازی و مشاهده تاریخچه چت وب‌اپ"
#: Label that removes the preview from the chat view.
PURGE_LABEL = "🗑️ حذف از صفحه"
#: The collapsible toggle rendered on the preview.
COLLAPSE_LABEL = "▾ نمایش تاریخچه"
EXPAND_LABEL = "▸ بستن تاریخچه"

#: ``callback_data`` prefixes owned by this module.
HISTORY_PREFIX = "hist:"
PURGE_DATA = "hist:purge"
COLLAPSE_DATA = "hist:collapse"

#: How long the preview may stay in the chat before it deletes itself.
PREVIEW_TTL_SECONDS = 600  # 10 minutes

#: How many messages one page of the preview shows.
PAGE_SIZE = 10

#: Set by :func:`schedule_purge` — a timer handle per chat, so a message that
#: is never closed still disappears.
_TIMERS: dict[tuple[str, str, str], Timer] = {}

#: Whether a preview message currently shows its expanded body.
_EXPANDED: dict[tuple[str, str, str], bool] = {}


def fetch_history(*, user_id: str, platform: str, limit: int = PAGE_SIZE) -> list[dict]:
    """Read the user's WebApp/AI history from the database.

    Args:
        user_id: Platform user id.
        platform: Platform name.
        limit: How many of the most recent messages to return.

    Returns:
        The newest ``limit`` messages as ``{"role", "text", "at"}`` dicts, in
        chronological order for display.
    """
    from apps.chat.models import ChatMessage

    rows = list(
        ChatMessage.objects.filter(platform=platform, platform_user_id=str(user_id)).order_by(
            "-created_at"
        )[:limit]
    )
    rows.reverse()
    return [
        {
            "role": row.role,
            "text": row.content,
            "at": str(row.created_at).replace("T", " ")[:16],
        }
        for row in rows
    ]


def history_text(*, user_id: str, platform: str, limit: int = PAGE_SIZE) -> str:
    """Render the history as one collapsible block of text.

    Args:
        user_id: Platform user id.
        platform: Platform name.
        limit: Messages to include.

    Returns:
        The Persian preview text; a friendly note when there is no history yet.
    """
    rows = fetch_history(user_id=user_id, platform=platform, limit=limit)
    header = "🧾 تاریخچه گفتگوی شما (وب‌اپ / هوش مصنوعی)\n" "━━━━━━━━━━━━━━━━━\n"
    if not rows:
        return header + "\nهنوز پیامی در تاریخچه شما ثبت نشده است."

    lines = [header, f"تعداد پیام‌های نمایش‌داده‌شده: {len(rows)}\n"]
    for row in rows:
        who = "شما" if row["role"] == "user" else "دستیار"
        text = (row["text"] or "").strip().replace("\n", " ")
        if len(text) > 300:
            text = text[:300] + "…"
        lines.append(f"• [{row['at']}] {who}: {text}")
    lines.append("\nاین فقط نمایش است؛ حذف این پیام تاریخچه شما را پاک نمی‌کند.")
    return "\n".join(lines)


def history_ikb() -> dict:
    """The preview keyboard: collapse toggle + purge + home."""
    from apps.platforms.bale import build_inline_markup

    return build_inline_markup(
        [
            [{"text": COLLAPSE_LABEL, "callback_data": COLLAPSE_DATA}],
            [{"text": PURGE_LABEL, "callback_data": PURGE_DATA}],
            [{"text": "🏠 منوی اصلی", "callback_data": "nav:home"}],
        ]
    )


def show_history(handler, chat_id: str, user_id: str) -> None:
    """Send the history preview and arm its auto-purge.

    Args:
        handler: Command handler.
        chat_id: Chat to post the preview in.
        user_id: Whose history to show.
    """
    text = history_text(user_id=str(user_id), platform=handler.platform_name)
    message_id = ""
    try:
        from apps.platforms.registry import get_connector

        connector = get_connector(handler.platform_name)
        sent = connector.send_message_with_markup(chat_id, text, history_ikb())
        if isinstance(sent, dict):
            message_id = str(sent.get("message_id") or sent.get("result_id") or "")
    except Exception:  # pragma: no cover - a render failure must not 500
        logger.exception("Could not render the history preview")
        handler.send_message(chat_id, text)
    if message_id.isdigit():
        schedule_purge(handler.platform_name, chat_id, int(message_id))


def purge_message(platform: str, chat_id: str, message_id: str) -> bool:
    """Delete the preview message (never touches the stored history).

    Args:
        platform: Platform name.
        chat_id: Chat the preview lives in.
        message_id: The preview message id.

    Returns:
        ``True`` when the message was deleted.
    """
    if not str(message_id or "").isdigit():
        return False
    try:
        from apps.platforms.registry import get_connector

        get_connector(platform).delete_message(chat_id, int(message_id))
        return True
    except Exception:  # pragma: no cover - platform without delete support
        logger.debug("Could not delete the history preview", exc_info=True)
        return False


def schedule_purge(platform: str, chat_id: str, message_id: int) -> None:
    """Delete the preview after the TTL unless the user closed it first.

    Uses a background timer so an abandoned preview cannot linger: the database
    rows are untouched, only the chat message goes away.

    Args:
        platform: Platform name.
        chat_id: Chat the preview lives in.
        message_id: The preview message id.
    """
    key = (platform, str(chat_id), str(message_id))

    def _fire() -> None:
        _TIMERS.pop(key, None)
        purge_message(platform, str(chat_id), str(message_id))

    timer = threading_timer(PREVIEW_TTL_SECONDS, _fire)
    _TIMERS[key] = timer
    timer.daemon = True
    timer.start()


def cancel_purge(platform: str, chat_id: str, message_id: str) -> None:
    """Cancel a scheduled purge (the user closed the preview themselves).

    Args:
        platform: Platform name.
        chat_id: Chat the preview lives in.
        message_id: The preview message id.
    """
    timer = _TIMERS.pop((platform, str(chat_id), str(message_id)), None)
    if timer is not None:
        try:
            timer.cancel()
        except Exception:  # pragma: no cover - defensive
            logger.debug("Could not cancel the purge timer", exc_info=True)


def threading_timer(seconds: float, func) -> Timer:
    """Return a timer handle (indirection keeps tests patchable).

    Args:
        seconds: Delay before the callback runs.
        func: The callback.

    Returns:
        A :class:`threading.Timer`.
    """
    return Timer(seconds, func)


__all__ = [
    "COLLAPSE_DATA",
    "COLLAPSE_LABEL",
    "EXPAND_LABEL",
    "HISTORY_LABEL",
    "HISTORY_PREFIX",
    "PREVIEW_TTL_SECONDS",
    "PURGE_DATA",
    "PURGE_LABEL",
    "cancel_purge",
    "fetch_history",
    "history_ikb",
    "history_text",
    "purge_message",
    "purge_user_history",
    "schedule_purge",
    "show_history",
]


def register() -> None:
    """Register the ``hist:`` callback prefix (idempotent)."""
    from apps.bridge.callbacks import register_callback

    register_callback(HISTORY_PREFIX, handle_callback)


def handle_callback(
    *,
    platform: str,
    callback_data: str,
    callback_query_id: str,
    user_id: str,
    chat_id: str,
    message_id: str = "",
) -> None:
    """Handle ``hist:collapse`` / ``hist:purge`` presses.

    Both buttons only ever touch the **preview message**: collapsing hides the
    body behind a one-line summary, purging deletes the message. Neither one
    deletes the stored history.

    Args:
        platform: Platform name.
        callback_data: The pressed ``callback_data``.
        callback_query_id: Id used to acknowledge the press.
        user_id: Who pressed.
        chat_id: Chat the preview lives in.
        message_id: Message carrying the buttons.
    """
    from apps.platforms.registry import get_connector

    token = callback_data[len(HISTORY_PREFIX) :]
    try:
        get_connector(platform).answer_callback_query(callback_query_id, "")
    except Exception:  # pragma: no cover - a lost spinner is cosmetic
        logger.debug("Could not answer the history callback", exc_info=True)

    if token == "purge":
        # The user asked for it: drop the message and cancel the auto-purge.
        cancel_purge(platform, chat_id, message_id)
        purge_message(platform, chat_id, message_id)
        reset_toggle(platform, chat_id, message_id)
        return

    if token == "collapse":
        _toggle_collapse(platform, chat_id, user_id, message_id)


def _collapsed_text(*, user_id: str, platform: str) -> str:
    """The one-line summary shown while the history is collapsed."""
    rows = fetch_history(user_id=user_id, platform=platform, limit=PAGE_SIZE)
    return f"🧾 تاریخچه گفتگو ({len(rows)} پیام آخر) — برای باز کردن بزنید ▸"


def _expanded_text(*, user_id: str, platform: str) -> str:
    """The full history body shown while expanded."""
    return history_text(user_id=user_id, platform=platform, limit=PAGE_SIZE)


def _collapsed_ikb() -> dict:
    """Keyboard of the collapsed state (expand + purge + home)."""
    from apps.platforms.bale import build_inline_markup

    return build_inline_markup(
        [
            [{"text": EXPAND_LABEL, "callback_data": COLLAPSE_DATA}],
            [{"text": PURGE_LABEL, "callback_data": PURGE_DATA}],
            [{"text": "🏠 منوی اصلی", "callback_data": "nav:home"}],
        ]
    )


def _toggle_collapse(platform: str, chat_id: str, user_id: str, message_id: str) -> None:
    """Flip the preview between its expanded and collapsed bodies.

    The connectors expose no message read-back, so the state is tracked in
    this module instead: the press count flips the body. That keeps the toggle
    honest without an extra API call.

    Args:
        platform: Platform name.
        chat_id: Chat the preview lives in.
        user_id: Whose history it shows.
        message_id: The preview message id.
    """
    if not str(message_id or "").isdigit():
        return
    from apps.platforms.registry import get_connector

    key = (platform, str(chat_id), str(message_id))
    # An odd count means the body is expanded (the preview starts expanded).
    expanded_now = _EXPANDED.get(key, True)
    _EXPANDED[key] = not expanded_now

    expanded = _expanded_text(user_id=str(user_id), platform=platform)
    collapsed = _collapsed_text(user_id=str(user_id), platform=platform)
    text, markup = (collapsed, _collapsed_ikb()) if expanded_now else (expanded, history_ikb())
    try:
        get_connector(platform).edit_message_text(chat_id, int(message_id), text, markup)
        # The timer keeps running: an open preview still auto-deletes.
    except Exception:  # pragma: no cover - platform without edit support
        logger.debug("Could not collapse the history preview", exc_info=True)


def reset_toggle(platform: str, chat_id: str, message_id: str) -> None:
    """Forget the expand/collapse state of a preview (it is gone or purged).

    Args:
        platform: Platform name.
        chat_id: Chat the preview lived in.
        message_id: The preview message id.
    """
    _EXPANDED.pop((platform, str(chat_id), str(message_id)), None)


def purge_user_history(*, user_id: str, platform: str) -> int:
    """Delete a user's stored chat history (admin bulk-cleanup only).

    This is deliberately the *only* function that removes history rows. The
    per-message ``🗑️ حذف از صفحه`` button and the 10-minute auto-purge both
    delete the chat message and leave the data alone, so nothing is ever lost
    without an explicit administrative action.

    Args:
        user_id: Whose history to purge.
        platform: Platform name.

    Returns:
        The number of deleted rows.
    """
    from apps.chat.models import ChatMessage

    deleted, _ = ChatMessage.objects.filter(
        platform=platform, platform_user_id=str(user_id)
    ).delete()
    return deleted


register()
