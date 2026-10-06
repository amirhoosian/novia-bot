"""Screen content + the edit-in-place navigation router.

Pressing an inline button does **not** send a new message: the original
message is edited in place, which keeps the chat clean. Falls back to sending a
new message when the client cannot edit (old Bale clients, no message id).
"""

from __future__ import annotations

import logging

from config.feature_flags import FEATURE_FLAGS

from . import keyboards as K
from .callbacks import register_callback
from .uistate import remember_render, retire_message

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
    K.TOOLS: (
        "🛠 <b>ابزارها</b>\n"
        "━━━━━━━━━━━━━━━━━\n"
        "یکی از دو دستهٔ زیر را انتخاب کنید:\n"
        "• 🤖 ابزارها و دستیار هوش مصنوعی\n"
        "• 📁 ابزارها و پردازش فایل"
    ),
    K.AI: (
        "🤖 <b>هوش مصنوعی</b>\n\n"
        "روی دکمهٔ مورد نظر بزنید و پیام خود را بنویسید:\n"
        "• 💬 پرسش — سوالتان را بفرستید\n"
        "• 📝 خلاصه — متن را بفرستید تا خلاصه شود\n"
        "• 🌐 ترجمه — زبان و متن را بنویسید\n\n"
        "این بخش به AI_API_KEY نیاز دارد؛ اگر تنظیم نشده باشد پیام\n"
        "«در حال راه‌اندازی» دریافت می‌کنید."
    ),
    K.AI_TOOLS: (
        "🤖 <b>ابزارها و دستیار هوش مصنوعی</b>\n"
        "━━━━━━━━━━━━━━━━━\n"
        "• 💬 چت و گفتگو — سؤالتان را بپرسید\n"
        "• 📷 استخراج متن / دیداری — عکس یا تصویر را رونویسی کنید"
    ),
    K.FILE_TOOLS: (
        "📁 <b>ابزارها و پردازش فایل</b>\n"
        "━━━━━━━━━━━━━━━━━\n"
        "• 🔄 تبدیل فرمت — بین فرمت‌های مختلف\n"
        "• 🔐 قفل / 🔓 بازکردن رمز PDF\n"
        "• 🛠️ ترمیم فایل — بازسازی فایل آسیب‌دیده\n"
        "• 💥 خراب‌کننده فایل — خراب‌سازی عمدی (ددلاین)"
    ),
    K.FILE_PDF: (
        "📄 <b>ابزارهای اختصاصی PDF</b>\n"
        "━━━━━━━━━━━━━━━━━\n"
        "• 🔗 ادغام — چند PDF را یکی کنید\n"
        "• ✂️ جداسازی/حذف صفحات — انتخاب صفحه‌های دلخواه\n"
        "• 🖼️ تبدیل PDF↔عکس\n"
        "• 📉 فشرده‌سازی و 🔄 چرخاندن صفحات\n"
        "• 🔐 رمزگذاری / 🔓 بازکردن رمز\n"
        "• 📑 واترمارک"
    ),
    K.FILE_CONVERT: (
        "🔄 <b>تبدیل فرمت اسناد و اسلاید</b>\n"
        "━━━━━━━━━━━━━━━━━\n"
        "• Word ↔ PDF\n"
        "• PowerPoint (.pptx) ↔ PDF\n"
        "• 📝 استخراج متن فارسی (OCR) به فایل TXT\n"
        "• 🖼️ استخراج تصاویر داخل PDF"
    ),
    K.FILE_PROJECT: (
        "🛠️ <b>ابزارهای پروژه‌ای و کاربردی</b>\n"
        "━━━━━━━━━━━━━━━━━\n"
        "• 🛠️ ترمیم فایل آسیب‌دیده / 💥 خراب‌کننده (تمدید ددلاین)\n"
        "• 📁 ساخت پوشه پروژه با README و .gitignore\n"
        "• 🗜️ فشرده‌سازی و استخراج ZIP\n"
        "• 🏷️ تغییر نام دسته‌جمعی"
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
        "🔢 شماره‌گذاری خطوط • ↩️ وارونه‌سازی متن\n\n"
        "🔒 <b>امنیت و مخفی‌سازی</b>\n"
        "🔒 قفل فایل • 🔓 باز کردن قفل فایل\n"
        "💧 واترمارک عکس • 🕵️ متن مخفی • 👁 استخراج متن مخفی"
    ),
    K.WALLET: (
        "👛 <b>کیف پول</b>\n\n"
        "همه کارها با دکمه‌های همین صفحه انجام می‌شود:\n"
        "• 👛 موجودی — دکمه «موجودی»\n"
        "• 📄 تراکنش‌ها — دکمه «تراکنش‌ها»\n"
        "• ⬆️ شارژ — دکمه «شارژ کیف پول»\n\n"
        "پرداخت اشتراک‌ها کارت‌به‌کارت است و پس از تایید مدیر فعال می‌شود."
    ),
    K.SUBS: (
        "⭐ <b>اشتراک</b>\n\n"
        "خرید، تمدید و لغو فقط با دکمه‌های همین صفحه:\n"
        "• 📦 پلن‌ها — دکمه «پلن‌ها»\n"
        "• ⭐ اشتراک من — دکمه «اشتراک من»\n"
        "• 🛒 خرید یا تمدید — دکمه «خرید / تمدید»\n"
        "• 🚫 لغو — دکمه «لغو اشتراک»\n\n"
        "پرداخت کارت‌به‌کارت انجام می‌شود؛ رسید را بفرستید تا تایید شود."
    ),
    K.HELP: (
        "❓ <b>راهنمای سریع</b>\n\n"
        "هر بخش را با دکمه‌های زیر باز کنید — نیازی به تایپ دستور نیست:\n"
        "📋 پایه • 🤖 هوش مصنوعی • 🧰 ابزار فایل\n"
        "💳 پرداخت و اشتراک • 👛 کیف پول\n\n"
        "برای فهرست کامل دستورها: /help"
    ),
    K.STATUS: (
        "🩺 <b>وضعیت سرویس‌ها</b>\n\n"
        "دکمهٔ «🔄 بروزرسانی» را بزنید تا وضعیت دقیق هر سرویس "
        "(فعال / در حال توسعه / غیرفعال) نمایش داده شود."
    ),
    K.ABOUT: (
        "ℹ️ <b>درباره ربات</b>\n\n"
        "نام: نویدیا — دستیار دانشجویی\n"
        "پلتفرم: تلگرام\n"
        "نسخه: ۲٫۰\n\n"
        "بیشتر ابزارهای فایل کاملاً آفلاین کار می‌کنند."
    ),
    K.HISTORY: (
        "📄 <b>تراکنش‌های کیف پول</b>\n\n"
        "دکمهٔ «📄 تراکنش‌ها» را بزنید تا فهرست آخرین تراکنش‌ها نمایش داده شود."
    ),
    K.MY_SUB: (
        "⭐ <b>اشتراک من</b>\n\n"
        "دکمهٔ «⭐ اشتراک من» را بزنید تا وضعیت و زمان انقضای اشتراک نشان داده شود."
    ),
    K.PLANS: (
        "📦 <b>پلن‌ها</b>\n\n"
        "دکمهٔ «📦 پلن‌ها» را بزنید تا فهرست پلن‌ها و قیمت‌ها همراه دکمه خرید باز شود."
    ),
}


def screen_text(screen: str) -> str:
    """Return the title/body for a screen.

    Args:
        screen: Screen id.

    Returns:
        The Persian screen text (the file screen also lists the special tools
        while ``FILE_TOOLS_SUITE`` is on).
    """
    text = _SCREEN_TEXT.get(screen, _SCREEN_TEXT[K.HOME])
    if screen == K.FILES and FEATURE_FLAGS["FILE_TOOLS_SUITE"]:
        return (
            f"{text}\n\n"
            "🛠 <b>ابزارهای ویژه</b>\n"
            "🔥 خراب‌کردن فایل — هدر فایل عمداً خراب می‌شود\n"
            "🩹 ترمیم فایل — بازسازی PDF یا آرشیو آسیب‌دیده"
        )
    return text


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
    user_id: str = "",
) -> None:
    """Show a screen, editing in place when possible.

    Args:
        platform: Platform name.
        chat_id: Chat to render in.
        text: Screen text.
        markup: The screen keyboard.
        message_id: Id of the message being navigated, when known.
        user_id: Who triggered the render (recorded in the FSM row).
    """
    connector = _connector(platform)
    if message_id and message_id.isdigit():
        try:
            connector.edit_message_text(chat_id, int(message_id), text, markup)
            # The edited message *is* the panel now — keep the FSM in sync.
            remember_render(platform, chat_id, message_id, markup, user_id=user_id)
            return
        except Exception:
            logger.info("editMessageText failed, sending a new message instead")
    result = connector.send_message_with_markup(chat_id, text, markup)
    if isinstance(result, dict):
        remember_render(platform, chat_id, result.get("message_id", ""), markup, user_id=user_id)


def show_screen(
    *,
    platform: str,
    chat_id: str,
    screen: str,
    text: str | None = None,
    markup: dict | None = None,
    message_id: str = "",
    user_id: str = "",
) -> None:
    """Render a screen to the user (used by commands and by navigation).

    Args:
        platform: Platform name.
        chat_id: Chat id.
        screen: Screen id.
        text: Optional override for the screen text.
        markup: Optional override for the keyboard.
        message_id: Message to edit in place; empty sends a new message.
        user_id: Who triggered the render (recorded in the FSM row).
    """
    _render(
        platform=platform,
        chat_id=chat_id,
        text=text or screen_text(screen),
        markup=(
            markup
            if markup is not None
            else K.keyboard_for(screen) or K.main_menu_ikb(user_id=user_id, platform=platform)
        ),
        message_id=message_id,
        user_id=user_id,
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

    Four screens are *data* screens (transactions, plans, my subscription,
    status): rendering their static text would tell the user to go type a
    command, which is exactly the raw-guide UX the buttons exist to remove.
    Those run their command instead — the button **is** the command.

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

    command = SCREEN_COMMANDS.get(screen)
    if command:
        if _run_screen_command(platform, target, user_id, message_id, command):
            return
    try:
        show_screen(
            platform=platform,
            chat_id=target,
            screen=screen,
            message_id=message_id,
        )
    except Exception:  # pragma: no cover - never break the webhook
        logger.exception("Navigation to %s failed", screen)


def _run_screen_command(
    platform: str, target: str, user_id: str, message_id: str, command: str
) -> bool:
    """Run the command behind a data screen.

    Args:
        platform: Platform name.
        target: Chat to answer in.
        user_id: Who pressed the button.
        message_id: Pressed message, whose keyboard is retired first.
        command: Command to run (``/history`` …).

    Returns:
        ``True`` when a handler ran the command; ``False`` falls back to the
        static screen text.
    """
    from .commands import get_command_handler

    handler = get_command_handler(platform)
    if handler is None:  # pragma: no cover - platform always registered in v1
        return False
    retire_message(platform, target, message_id)
    try:
        handler.handle_command(target, user_id, command)
    except Exception:  # pragma: no cover - never break the webhook
        logger.exception("Screen command %s failed", command)
        return False
    return True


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

    The pressed menu is retired first — deleted under ``PANEL_LIFECYCLE``,
    its buttons stripped otherwise: the button starts a new state, and a
    menu left behind would offer actions the chat has already moved past.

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
    if command is None:
        # Screens (``👤 حساب کاربری`` → 📜 تاریخچه) are buttons too: without
        # this lookup they would answer "this button is not active yet".
        command = SCREEN_COMMANDS.get(action)
    if command is None and action.startswith("buy:"):
        # Dynamic plan purchase: "buy:pro" → "/subscribe pro"
        command = f"/subscribe {action.split(':', 1)[1]}"
    if command is None and action.startswith("f:"):
        # Every file tool is also a command ("/f:pdf_lock" → "/pdf_lock"), so a
        # tool button never needs an entry here to work.
        from apps.files.models import FileAction

        tool = action.split(":", 1)[1]
        if tool in FileAction.values:
            command = f"/{tool}"
    try:
        connector = _connector(platform)
        connector.answer_callback_query(callback_query_id, "")
    except Exception:  # pragma: no cover
        logger.debug("Could not answer callback query")
    if command is None:
        handler.send_message(target, "این دکمه هنوز فعال نشده است.")
        return
    # Zero-clutter rule: the menu that offered the workflow must not survive
    # it — delete the parent (legacy behaviour: strip its buttons).
    retire_message(platform, target, message_id)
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
    "w:topup": "/topup",
    "sub:buy": "/subscribe",
    "sub:cancel": "/cancel_subscription",
    "h:basic": "/help",
    "h:files": "/files",
    "h:sub": "/plans",
    "h:wallet": "/wallet",
}

#: Data screens: their buttons run the command that produces real content
#: (a transaction list, the plan cards, the live status report) instead of
#: showing a static "type this command" placeholder.
SCREEN_COMMANDS: dict[str, str] = {
    K.HISTORY: "/history",
    K.PLANS: "/plans",
    K.MY_SUB: "/my_subscription",
    K.STATUS: "/status",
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
