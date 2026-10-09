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
#: Carries the ``MENU_V2`` rows, the relabelled predecessors of those rows and
#: the legacy labels: a client whose keyboard predates the rollout must keep
#: navigating.
SCREEN_LABELS: dict[str, str] = {
    "📚 خدمات دانشجویی": kb.HOME,
    "🤖 هوش مصنوعی": kb.AI,
    "🤖 ابزارهای هوش مصنوعی": kb.AI,
    # The combined tools key opens the compact category picker (tier-1) rather
    # than dumping the user into one of the two full menus.
    "🛠️ ابزارهای هوش مصنوعی و فایل": kb.TOOLS,
    "📁 ابزارها و پردازش فایل": kb.FILES,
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
    from apps.users.profile import profile_text

    return profile_text(str(user_id), handler.platform_name)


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
    if label in {"💰 کیف پول", "💳 کیف پول من"}:
        handler.handle_wallet(chat_id, user_id)
        return True
    if label in {"📦 خرید اشتراک & پلن‌ها", "📦 خرید اشتراک و پلن‌ها"}:
        # The plans dashboard: subscription status + the buyable tiers.
        handler.handle_plans(chat_id, user_id)
        return True
    if label == kb.ADMIN_TRIGGER_LABEL:
        # Dynamic RBAC: the row only exists on an admin's keyboard, and the
        # command itself denies anyone who is not an admin anyway.
        from apps.adminpanel.commands import handle_admin

        handle_admin(handler, chat_id, user_id, "/admin")
        return True
    if label == kb.ADMIN_PANEL_LABEL:
        # The operational Admin panel — available to every authorized Admin.
        from apps.adminpanel.commands import _open_admin_panel

        _open_admin_panel(handler, chat_id, user_id, "/apanel")
        return True
    if label == "👤 حساب کاربری":
        from apps.bridge.keyboards import account_ikb

        handler.send_screen(
            chat_id,
            _account_text(handler, user_id),
            kb.HOME,
            markup=account_ikb(),
            user_id=user_id,
        )
        return True

    # Zero-clutter: the WebApp history renders as ONE collapsible preview
    # message that auto-deletes itself if the user never closes it.
    from .history import HISTORY_LABEL, show_history

    if label == HISTORY_LABEL:
        show_history(handler, chat_id, user_id)
        return True

    if label in {
        "📩 پشتیبانی",
        "📩 پشتیبانی و تیکت",
        "📩 پشتیبانی و ثبت تیکت",
        "📋 تیکت‌های من",
    }:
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


def is_reply_key_label(text: str) -> bool:
    """Whether ``text`` was a press of *any* hard (reply) keyboard.

    Covers the main menu (``MENU_V2`` + legacy rows + the admin trigger) and
    the legacy admin reply keyboard. Every such press is navigation: it must
    retire the inline panel alive in the chat (zero-clutter rule) and never
    be treated as a typed message.

    Args:
        text: Raw message text.

    Returns:
        ``True`` for a reply-keyboard label.
    """
    if is_main_menu_label(text):
        return True
    from apps.adminpanel.keyboards import permission_keys_from_labels

    return bool(permission_keys_from_labels([(text or "").strip()]))


__all__ = [
    "SCREEN_LABELS",
    "handle_main_menu_text",
    "is_main_menu_label",
    "is_reply_key_label",
]
