"""Mandatory channel-membership gate.

When ``FEATURE_FORCE_JOIN`` is on and ``FORCE_JOIN_CHANNELS`` names at least
one channel, the bot refuses to answer a non-member. The check is server-side
(``getChatMember``), so a user cannot bluff their way through it:

1. the update is answered with one gate message;
2. the message offers the join link and a ``[✅ تایید عضویت]`` button;
3. pressing the button re-verifies immediately — no restart, no cache.

Platforms that cannot answer ``getChatMember`` (Bale has no such method) skip
the check rather than locking the whole platform out; that is logged.
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

#: ``callback_data`` of the "I joined, check again" button.
VERIFY_PREFIX = "join:"

#: Telegram statuses that mean "not a member any more".
NON_MEMBER_STATUSES = frozenset({"left", "kicked"})

#: The gate message shown instead of running a command.
GATE_TEXT = (
    "🔒 برای استفاده از ربات باید عضو کانال رسمی شوید.\n\n"
    "1️⃣ روی دکمه «عضویت در کانال» بزنید و عضو شوید\n"
    "2️⃣ سپس دکمه «🔄 بررسی عضویت» را بزنید"
)


def enabled() -> bool:
    """Whether the mandatory-channel gate is active.

    The gate is on when the owner turned ``mandatory_channel_subscribe`` on (or
    the ``FORCE_JOIN`` feature flag is set) **and** at least one channel is
    configured.

    Returns:
        ``True`` only when a channel is actually configured — a gate with no
        channel would lock every user out of a bot they cannot fix.
    """
    from apps.core import bot_settings
    from config.feature_flags import FEATURE_FLAGS

    if not required_channels():
        return False
    if FEATURE_FLAGS.get("FORCE_JOIN"):
        return True
    try:
        return bool(bot_settings.is_on(bot_settings.MANDATORY_CHANNEL_KEY))
    except Exception:  # pragma: no cover - bot_settings guards every read
        return False


def required_channels() -> list[str]:
    """The channels the gate enforces, admin setting first, env as a fallback.

    The owner configures the official channel at runtime
    (``mandatory_channel_username`` in admin settings), so the gate works
    without a redeploy. ``FORCE_JOIN_CHANNELS`` stays supported as a
    deployment-level fallback.

    Returns:
        Channel refs as configured — ``@channel``, a numeric id or a
        ``https://t.me/…`` link. Empty when nothing is configured.
    """
    from apps.core import bot_settings

    stored = []
    try:
        stored = [
            item.strip()
            for item in bot_settings.get(bot_settings.CHANNEL_KEY).replace("،", ",").split(",")
            if item.strip()
        ]
    except Exception:  # pragma: no cover - bot_settings guards every read
        stored = []

    env_raw = os.getenv("FORCE_JOIN_CHANNELS", "")
    env = [item.strip() for item in env_raw.replace("،", ",").split(",") if item.strip()]

    # The admin setting wins, but an operator-set channel is never dropped.
    seen: list[str] = []
    for item in [*stored, *env]:
        if item not in seen:
            seen.append(item)
    return seen


def chat_ref(channel: str) -> str:
    """Return the id to send ``getChatMember`` with.

    Args:
        channel: One configured entry (``@name``, ``-100…`` or a t.me link).

    Returns:
        What Telegram expects in ``chat_id``.
    """
    text = channel.strip()
    if "t.me/" in text:
        text = "@" + text.split("t.me/", 1)[1].strip("/").split("/")[0]
    if text.isdigit() or (text.startswith("-") and text[1:].isdigit()):
        return text
    return text if text.startswith("@") else f"@{text}"


def invite_url(channel: str) -> str:
    """Return the URL the join button opens.

    Args:
        channel: One configured entry.

    Returns:
        A public ``https://t.me/…`` link (never an invite hash — those expire).
    """
    text = channel.strip()
    if "t.me/" in text:
        return f"https://t.me/{text.split('t.me/', 1)[1].strip('/').split('/')[0]}"
    if text.startswith("@"):
        return f"https://t.me/{text[1:]}"
    return f"https://t.me/{text.lstrip('-')}"


def member_status(platform: str, channel: str, user_id: str) -> str | None:
    """Ask the platform whether ``user_id`` is a member of ``channel``.

    Args:
        platform: Platform name (``telegram`` / ``bale``).
        channel: Configured channel entry.
        user_id: User to check.

    Returns:
        The raw member status (``member``, ``administrator``, ``left`` …), or
        ``None`` when the platform cannot answer the question at all. ``None``
        is treated as "let them through": a missing API must never lock every
        user out of the bot.
    """
    from apps.platforms.registry import get_connector

    connector = get_connector(platform)
    getter = getattr(connector, "get_chat_member", None)
    if getter is None:
        return None
    try:
        result = getter(chat_ref(channel), user_id)
    except Exception:  # bot kicked out of the channel / API hiccup
        logger.warning("getChatMember failed for %s on %s", channel, platform, exc_info=True)
        return None
    if not isinstance(result, dict):
        return None
    return str(result.get("status") or "") or None


def missing_channel(platform: str, user_id: str) -> str:
    """Return the first channel the user is not in ("" when they are in all).

    Args:
        platform: Platform name.
        user_id: User to check.

    Returns:
        The configured entry that is still missing, or ``""``.
    """
    for channel in required_channels():
        status = member_status(platform, channel, user_id)
        if status is None:
            continue  # unverifiable → pass (documented above)
        if status in NON_MEMBER_STATUSES:
            return channel
    return ""


def gate_buttons() -> dict:
    """Build the gate keyboard: join link + re-check button.

    Returns:
        An ``InlineKeyboardMarkup`` body.
    """
    from apps.platforms.bale import build_inline_markup

    rows: list[list[dict]] = [
        [{"text": f"📢 عضویت در {channel}", "url": invite_url(channel)}]
        for channel in required_channels()[:3]
    ]
    rows.append([{"text": "🔄 بررسی عضویت", "callback_data": f"{VERIFY_PREFIX}verify"}])
    rows.append([{"text": "🏠 منوی اصلی", "callback_data": "nav:home"}])
    return build_inline_markup(rows)


def send_gate(platform: str, chat_id: str) -> None:
    """Send the gate message with its buttons (never raises).

    Args:
        platform: Platform name.
        chat_id: Chat to answer in.
    """
    try:
        from apps.platforms.registry import get_connector

        get_connector(platform).send_message_with_markup(chat_id, GATE_TEXT, gate_buttons())
    except Exception:  # a gate we cannot render must not 500 the webhook
        logger.exception("Could not render the channel gate for %s", chat_id)


def handle_verify(
    *,
    platform: str,
    callback_query_id: str,
    user_id: str,
    chat_id: str,
    message_id: str = "",
    **_ignored,
) -> None:
    """Handle ``[✅ تایید عضویت]`` — re-check membership and answer in place.

    Args:
        platform: Platform name.
        callback_query_id: Id used to acknowledge the press.
        user_id: Who pressed the button.
        chat_id: Chat the gate message lives in.
        message_id: Message to rewrite once membership is confirmed.
    """
    from apps.platforms.registry import get_connector

    connector = get_connector(platform)
    missing = missing_channel(platform, user_id)
    try:
        connector.answer_callback_query(
            callback_query_id, "" if not missing else "⏳ هنوز عضو نشده‌اید"
        )
    except Exception:  # pragma: no cover - cosmetic
        logger.debug("Could not answer the join callback", exc_info=True)
    if missing:
        return
    confirmed = "✅ عضویت شما تایید شد! حالا می‌توانید از ربات استفاده کنید."
    if message_id and str(message_id).isdigit():
        try:
            connector.edit_message_text(chat_id, int(message_id), confirmed, gate_buttons())
            return
        except Exception:  # old clients cannot edit — fall back to a new message
            logger.debug("editMessageText failed for the join gate", exc_info=True)
    try:
        connector.send_message(chat_id, confirmed)
    except Exception:  # pragma: no cover - network
        logger.exception("Could not confirm membership to %s", chat_id)


def register() -> None:
    """Register the ``join:`` callback prefix (idempotent)."""
    from .callbacks import register_callback

    register_callback(VERIFY_PREFIX, handle_verify)


register()
