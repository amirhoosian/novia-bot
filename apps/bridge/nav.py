"""Screen content + the edit-in-place navigation router.

Pressing an inline button does **not** send a new message: the original
message is edited in place, which keeps the chat clean. Falls back to sending a
new message when the client cannot edit (old Bale clients, no message id).
"""

from __future__ import annotations

import logging

from . import keyboards as K
from .callbacks import register_callback

logger = logging.getLogger(__name__)

NAV_PREFIX = "nav:"
ACT_PREFIX = "act:"

#: screen id -> (title, body builder)
_SCREEN_TEXT: dict[str, str] = {
    K.HOME: (
        "🏠 <b>منوی اصلی</b>\n\n"
        "یکی از بخش‌های زیر را انتخاب کنید:\n"
        "• 🤖 هوش مصنوعی — پرسش، خلاصه، ترجمه\n"
        "• 🧰 ابزار فایل — کارهای آفلاین روی فایل و متن\n"
        "• 👛 کیف پول — موجودی و تراکنش‌ها\n"
        "• ⭐ اشتراک — پلن‌ها و وضعیت اشتراک"
    ),
    K.AI: (
        "🤖 <b>هوش مصنوعی</b>\n\n"
        "• 💬 پرسش — سوال خود را بعد از /ask بنویسید\n"
        "• 📝 خلاصه — متن را بفرستید تا خلاصه شود\n"
        "• 🌐 ترجمه — /translate en متن\n\n"
        "این بخش به AI_API_KEY نیاز دارد؛ اگر تنظیم نشده باشد پیام\n"
        "«در حال راه‌اندازی» دریافت می‌کنید."
    ),
    K.FILES: (
        "🧰 <b>ابزارهای آفلاین فایل</b>\n"
        "━━━━━━━━━━━━━━━━━\n"
        "این ابزارها بدون اینترنت و بدون AI کار می‌کنند؛ اول دکمه را بزنید،\n"
        "بعد فایل یا متن را بفرستید.\n\n"
        "📄 <b>PDF</b>\n"
        "🧩 ادغام • ✂️ تقسیم • 🗜 فشرده‌سازی • 📝 استخراج متن • 🔄 تبدیل\n"
        "🔒 قفل • 🔓 باز کردن قفل • 💧 واترمارک\n"
        "🔄 چرخاندن صفحات • 🗑 حذف صفحات • ✂️ استخراج صفحات\n\n"
        "🖼️ <b>عکس</b>\n"
        "🖼️ عکس به PDF • 🔍 تایپ نوری (OCR)\n"
        "🖼️ PDF به عکس • 🎛 تغییر اندازه • 🗜️ فشرده‌سازی عکس\n\n"
        "📝 <b>متن</b>\n"
        "🔢 شمارش کلمات و عبارت • 🧹 حذف تکراری • ✂️ حذف فاصله\n"
        "🔠 بزرگ • 🔡 کوچک\n"
        "🔤 مرتب‌سازی خطوط • ✏️ تصحیح حروف فارسی\n"
        "🔢 شماره‌گذاری خطوط • ↩️ وارونه‌سازی متن"
    ),
    K.WALLET: (
        "👛 <b>کیف پول</b>\n\n"
        "• 👛 موجودی — دستور /wallet\n"
        "• 📄 تراکنش‌ها — دستور /history\n"
        "• ⬆️ شارژ — با مدیر تماس بگیرید تا کیف پول شما شارژ شود\n\n"
        "پرداخت اشتراک‌ها کارت‌به‌کارت است و پس از تایید مدیر فعال می‌شود."
    ),
    K.SUBS: (
        "⭐ <b>اشتراک</b>\n\n"
        "• 📦 پلن‌ها — /plans\n"
        "• ⭐ اشتراک من — /my_subscription\n"
        "• 🛒 خرید یا تمدید — /subscribe «کد پلن»\n"
        "• 🚫 لغو — /cancel_subscription\n\n"
        "پرداخت کارت‌به‌کارت انجام می‌شود؛ رسید را بفرستید تا تایید شود."
    ),
    K.HELP: (
        "❓ <b>راهنمای سریع</b>\n\n"
        "📋 پایه: /start /help /about /reset /status\n"
        "🤖 هوش مصنوعی: /ask /summarize /translate\n"
        "💳 اشتراک: /plans /subscribe /my_subscription /cancel_subscription\n"
        "👛 کیف پول: /wallet /history\n"
        "🧰 فایل: /extract /wordcount /convert /ocr /merge /split /compress\n"
        "🧹 متن: /upper /lower /trim /count /dedupe\n\n"
        "برای فهرست کامل: /help"
    ),
    K.STATUS: (
        "🩺 <b>وضعیت سرویس‌ها</b>\n\n"
        "برای دیدن وضعیت دقیق هر سرویس (فعال / در حال توسعه / غیرفعال)\n"
        "دستور /status را بزنید."
    ),
    K.ABOUT: (
        "ℹ️ <b>درباره ربات</b>\n\n"
        "نام: نویدیا — دستیار دانشجویی\n"
        "پلتفرم: تلگرام\n"
        "نسخه: ۲٫۰\n\n"
        "بیشتر ابزارهای فایل کاملاً آفلاین کار می‌کنند."
    ),
    K.HISTORY: (
        "📄 <b>تراکنش‌های کیف پول</b>\n\n" "برای دیدن فهرست تراکنش‌ها دستور /history را بزنید."
    ),
    K.MY_SUB: ("⭐ <b>اشتراک من</b>\n\n" "برای دیدن وضعیت اشتراک دستور /my_subscription را بزنید."),
    K.PLANS: ("📦 <b>پلن‌ها</b>\n\n" "برای دیدن پلن‌ها و قیمت‌ها دستور /plans را بزنید."),
}


def screen_text(screen: str) -> str:
    """Return the title/body for a screen.

    Args:
        screen: Screen id.

    Returns:
        The Persian screen text.
    """
    return _SCREEN_TEXT.get(screen, _SCREEN_TEXT[K.HOME])


def _connector(platform: str):
    """Return the platform connector (raises if the platform is unknown)."""
    from apps.platforms.registry import get_connector

    return get_connector(platform)


def _render(
    *,
    platform: str,
    chat_id: str,
    text: str,
    markup: dict,
    message_id: str,
) -> None:
    """Show a screen, editing in place when possible.

    Args:
        platform: Platform name.
        chat_id: Chat to render in.
        text: Screen text.
        markup: The screen keyboard.
        message_id: Id of the message being navigated, when known.
    """
    connector = _connector(platform)
    if message_id and message_id.isdigit():
        try:
            connector.edit_message_text(chat_id, int(message_id), text, markup)
            return
        except Exception:
            logger.info("editMessageText failed, sending a new message instead")
    connector.send_message_with_markup(chat_id, text, markup)


def show_screen(
    *,
    platform: str,
    chat_id: str,
    screen: str,
    text: str | None = None,
    markup: dict | None = None,
    message_id: str = "",
) -> None:
    """Render a screen to the user (used by commands and by navigation).

    Args:
        platform: Platform name.
        chat_id: Chat id.
        screen: Screen id.
        text: Optional override for the screen text.
        markup: Optional override for the keyboard.
        message_id: Message to edit in place; empty sends a new message.
    """
    _render(
        platform=platform,
        chat_id=chat_id,
        text=text or screen_text(screen),
        markup=markup if markup is not None else K.keyboard_for(screen) or K.main_menu_ikb(),
        message_id=message_id,
    )


def clear_inline_buttons(platform: str, chat_id: str, message_id: str) -> None:
    """Strip the glass keyboard off a message whose buttons were just used.

    Pressing a tool button starts a new state, so the keyboard of the message
    that started it must not stay behind offering the same buttons again.

    Args:
        platform: Platform name.
        chat_id: Chat the message lives in.
        message_id: Id of the message to strip; empty or non-numeric is a no-op.
    """
    if not message_id or not str(message_id).isdigit():
        return
    try:
        _connector(platform).edit_message_reply_markup(
            chat_id, int(message_id), {"inline_keyboard": []}
        )
    except Exception:  # pragma: no cover - a stale keyboard is cosmetic
        logger.debug("Could not clear the inline keyboard", exc_info=True)


def handle_nav_callback(
    *,
    platform: str,
    callback_data: str,
    callback_query_id: str,
    user_id: str,
    chat_id: str,
    message_id: str = "",
) -> None:
    """Handle a pressed navigation button by editing the message in place.

    Args:
        platform: Platform name.
        callback_data: ``nav:<screen>``.
        callback_query_id: Id used to acknowledge the press.
        user_id: Id of the user who pressed.
        chat_id: Chat the button belongs to.
        message_id: Message to edit; falls back to a new message.
    """
    screen = callback_data[len(NAV_PREFIX) :]
    target = chat_id or user_id
    try:
        connector = _connector(platform)
        connector.answer_callback_query(callback_query_id, "در حال باز کردن…")
    except Exception:  # pragma: no cover - toast is best-effort
        logger.debug("Could not answer callback query")
    try:
        show_screen(
            platform=platform,
            chat_id=target,
            screen=screen,
            message_id=message_id,
        )
    except Exception:  # pragma: no cover - never break the webhook
        logger.exception("Navigation to %s failed", screen)


def handle_act_callback(
    *,
    platform: str,
    callback_data: str,
    callback_query_id: str,
    user_id: str,
    chat_id: str,
    message_id: str = "",
) -> None:
    """Handle a pressed action button by running the matching command.

    The keyboard of the pressed message is removed first: the button starts a
    new state, and a keyboard left behind would offer actions the chat has
    already moved past.

    Args:
        platform: Platform name.
        callback_data: ``act:<group>:<verb>``.
        callback_query_id: Id used to acknowledge the press.
        user_id: Id of the user who pressed.
        chat_id: Chat the button belongs to.
        message_id: Message carrying the pressed button, when known.
    """
    action = callback_data[len(ACT_PREFIX) :]
    from .commands import get_command_handler

    handler = get_command_handler(platform)
    if handler is None:  # pragma: no cover - platform always registered in v1
        return
    target = chat_id or user_id

    command = ACTION_COMMANDS.get(action)
    if command is None and action.startswith("buy:"):
        # Dynamic plan purchase: "buy:pro" → "/subscribe pro"
        command = f"/subscribe {action.split(':', 1)[1]}"
    try:
        connector = _connector(platform)
        connector.answer_callback_query(callback_query_id, "")
    except Exception:  # pragma: no cover
        logger.debug("Could not answer callback query")
    if command is None:
        handler.send_message(target, "این دکمه هنوز فعال نشده است.")
        return
    clear_inline_buttons(platform, target, message_id)
    try:
        handler.handle_command(target, user_id, command)
    except Exception:  # pragma: no cover
        logger.exception("Action %s failed", action)


#: action id -> the command it runs
ACTION_COMMANDS: dict[str, str] = {
    "ai:ask": "/ask",
    "ai:summarize": "/summarize",
    "ai:translate": "/translate",
    "ai:reset": "/reset",
    "h:status": "/status",
    "f:extract": "/extract",
    "f:wordcount": "/wordcount",
    "f:convert": "/convert",
    "f:split": "/split",
    "f:merge": "/merge",
    "f:compress": "/compress",
    "f:ocr": "/ocr",
    "f:upper": "/upper",
    "f:lower": "/lower",
    "f:trim": "/trim",
    "f:dedupe": "/dedupe",
    "f:count": "/count",
    "w:balance": "/wallet",
    "w:topup": "/wallet",
    "sub:buy": "/subscribe",
    "sub:cancel": "/cancel_subscription",
    "h:basic": "/help",
    "h:files": "/files",
    "h:sub": "/plans",
    "h:wallet": "/wallet",
}


def register() -> None:
    """Register the navigation and action callbacks (idempotent)."""
    register_callback(NAV_PREFIX, handle_nav_callback)
    register_callback(ACT_PREFIX, handle_act_callback)


register()


__all__ = [
    "ACTION_COMMANDS",
    "clear_inline_buttons",
    "handle_act_callback",
    "handle_nav_callback",
    "register",
    "screen_text",
    "show_screen",
]
