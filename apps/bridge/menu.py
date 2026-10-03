"""Hard-keyboard (reply keyboard) main menu dispatch.

The persistent reply keyboard sent on ``/start`` (see ``MENU_KEYBOARD`` in
:mod:`apps.bridge.keyboards`) carries plain Persian labels, not commands, so a
tapped label has to select the screen itself — this module is that mapping.
Every label of the keyboard must be handled here or the button goes silent.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from config.feature_flags import FEATURE_FLAGS

from . import keyboards as kb

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .commands import CommandHandler

logger = logging.getLogger(__name__)

#: Hard-keyboard label → the screen it opens (labels handled by a command or
#: by the support app are listed here too, so nothing is silently dropped).
SCREEN_LABELS: dict[str, str] = {
    "📚 خدمات دانشجویی": kb.HOME,
    "🤖 هوش مصنوعی": kb.AI,
    "ℹ️ راهنما": kb.HELP,
}


def _account_text(handler: CommandHandler, user_id: str) -> str:
    """Build the "account" card shown for ``👤 حساب کاربری``.

    Args:
        handler: Command handler (provides the platform name).
        user_id: Caller id.

    Returns:
        The Persian card text.
    """
    return (
        "👤 حساب کاربری\n"
        "━━━━━━━━━━━━━━━━━\n"
        f"🆔 شناسه شما: {user_id}\n"
        f"📱 پلتفرم: {handler.platform_name}\n\n"
        "برای دیدن وضعیت اشتراک: «💎 اشتراک من»\n"
        "برای موجودی و شارژ: «💰 کیف پول»\n"
        "(دکمه‌های پایین صفحه)"
    )


def handle_main_menu_text(handler: CommandHandler, chat_id: str, user_id: str, text: str) -> bool:
    """Handle a tapped label of the hard main menu.

    Args:
        handler: Command handler.
        chat_id: Chat id to answer in.
        user_id: Caller id.
        text: The pressed label.

    Returns:
        ``True`` when the label belonged to the main menu.
    """
    label = (text or "").strip()
    if not label:
        return False

    screen = SCREEN_LABELS.get(label)
    if screen is not None:
        from .nav import screen_text

        handler.send_screen(chat_id, screen_text(screen), screen)
        return True

    if label == "💎 اشتراک من":
        handler.handle_my_subscription(chat_id, user_id)
        return True
    if label == "💰 کیف پول":
        handler.handle_wallet(chat_id, user_id)
        return True
    if label == "👤 حساب کاربری":
        handler.send_screen(chat_id, _account_text(handler, user_id), kb.HOME)
        return True

    if label in {"📩 پشتیبانی", "📋 تیکت‌های من"}:
        if not FEATURE_FLAGS["SUPPORT"]:
            handler.send_message(chat_id, "🚧 بخش پشتیبانی هنوز فعال نیست.")
            return True
        from apps.support.commands import handle_support_menu_label

        return handle_support_menu_label(handler, chat_id, user_id, label)

    return False


def is_main_menu_label(text: str) -> bool:
    """Whether ``text`` is one of the hard-keyboard labels.

    Args:
        text: Raw message text.

    Returns:
        ``True`` when pressing it would navigate instead of being a message.
    """
    return (text or "").strip() in set(kb.menu_labels())


__all__ = [
    "SCREEN_LABELS",
    "handle_main_menu_text",
    "is_main_menu_label",
]
