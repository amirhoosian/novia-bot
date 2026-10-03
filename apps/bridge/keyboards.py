"""Inline ("glass") keyboards for the user-facing commands.

Every helper returns a Bale ``InlineKeyboardMarkup`` — a JSON body ready to be
passed as ``reply_markup``. Buttons are ``(label, callback_data)`` pairs; the
labels are Persian while ``callback_data`` stays short ASCII because Bale
limits it to 64 bytes.

Navigation is *edit-in-place*: pressing a button re-renders the same message
instead of sending a new one (see :mod:`apps.bridge.nav`).

The admin panel's reply keyboard lives in ``apps.adminpanel.keyboards`` and is
deliberately untouched by this module.
"""

from __future__ import annotations

from apps.platforms.bale import build_inline_markup

#: ``callback_data`` prefix used by the navigation router.
NAV_PREFIX = "nav:"

#: Screen identifiers (also the ``callback_data`` suffix).
HOME = "home"
AI = "ai"
FILES = "files"
WALLET = "wallet"
SUBS = "subs"
PLANS = "plans"
HELP = "help"
STATUS = "status"
ABOUT = "about"
HISTORY = "history"
MY_SUB = "mysub"


def act_button(label: str, action: str) -> tuple[str, str]:
    """Build one action button (runs a command instead of changing screen).

    Args:
        label: Persian label shown on the button.
        action: Action id, e.g. ``f:extract`` or ``w:balance``.

    Returns:
        A ``(label, callback_data)`` pair.
    """
    return label, f"act:{action}"


def nav_button(label: str, screen: str) -> tuple[str, str]:
    """Build one navigation button.

    Args:
        label: Persian label shown on the button.
        screen: Target screen, see the constants above.

    Returns:
        A ``(label, callback_data)`` pair.
    """
    return label, f"{NAV_PREFIX}{screen}"


def back_home() -> list[tuple[str, str]]:
    """The standard "back to home" row."""
    return [nav_button("🏠 منوی اصلی", HOME)]


#: The always-visible hard (reply) keyboard — the main menu at the bottom of
#: the chat. Sent once on ``/start``; Telegram keeps it because the connector
#: marks it ``is_persistent``. Row order and labels are the product spec, so
#: :func:`apps.bridge.menu.handle_main_menu_text` must know every label here.
MENU_KEYBOARD: list[list[str]] = [
    ["📚 خدمات دانشجویی", "🤖 هوش مصنوعی"],
    ["💎 اشتراک من", "💰 کیف پول"],
    ["👤 حساب کاربری", "📩 پشتیبانی"],
    ["📋 تیکت‌های من", "ℹ️ راهنما"],
]

#: Text sent together with :data:`MENU_KEYBOARD` (one line explains why the
#: hard keys are there; the rest introduces the two new sections).
MENU_INTRO = (
    "👇 دکمه‌های زیر همیشه در پایین صفحه در دسترس شما هستند:\n"
    "📩 پشتیبانی — پیام مستقیم به ادمین\n"
    "📋 تیکت‌های من — پیگیری پاسخ‌ها"
)


def menu_labels() -> list[str]:
    """Every label of the hard main menu (flat order).

    Returns:
        The Persian button labels the user can tap.
    """
    return [label for row in MENU_KEYBOARD for label in row]


def main_menu_ikb() -> dict:
    """Main menu shown after /start and on the home screen.

    Returns:
        An ``InlineKeyboardMarkup`` with the five main sections.
    """
    return build_inline_markup(
        [
            [nav_button("🤖 هوش مصنوعی", AI), nav_button("🧰 ابزار فایل", FILES)],
            [nav_button("👛 کیف پول", WALLET), nav_button("⭐ اشتراک", SUBS)],
            [nav_button("❓ راهنما", HELP), nav_button("ℹ️ درباره", ABOUT)],
        ]
    )


def ai_answer_ikb() -> dict:
    """Keyboard attached to every AI answer (reset + way back home)."""
    return build_inline_markup(
        [
            [act_button("♻️ پاک کردن چت", "ai:reset")],
            back_home(),
        ]
    )


def ai_ikb() -> dict:
    """AI section menu."""
    return build_inline_markup(
        [
            [
                act_button("💬 پرسش از هوش مصنوعی", "ai:ask"),
                act_button("📝 خلاصه‌سازی", "ai:summarize"),
            ],
            [act_button("🌐 ترجمه", "ai:translate"), act_button("♻️ پاک کردن چت", "ai:reset")],
            [nav_button("🩺 وضعیت سرویس‌ها", STATUS)],
            back_home(),
        ]
    )


def files_ikb() -> dict:
    """Offline file-tools menu, grouped by section (PDF / images / text).

    The row order mirrors the section headers of the screen text
    (:mod:`apps.bridge.nav`), so the message and the keyboard read the same
    way. Every label here is one of :data:`apps.files.commands.MENU_LABELS`
    exactly once — ``test_every_menu_label_matches_the_keyboard`` enforces it.

    Returns:
        An ``InlineKeyboardMarkup`` with all the offline tools plus home.
    """
    return build_inline_markup(
        [
            # 📄 PDF
            [act_button("🧩 ادغام", "f:merge"), act_button("✂️ تقسیم", "f:split")],
            [
                act_button("🗜 فشرده‌سازی", "f:compress"),
                act_button("📄 استخراج متن", "f:extract"),
            ],
            [act_button("🔄 تبدیل", "f:convert"), act_button("🔒 قفل PDF", "f:pdf_lock")],
            [
                act_button("🔓 باز کردن قفل", "f:pdf_unlock"),
                act_button("💧 واترمارک", "f:pdf_watermark"),
            ],
            [
                act_button("🔄 چرخاندن صفحات", "f:pdf_rotate"),
                act_button("🗑 حذف صفحات", "f:pdf_delete_pages"),
            ],
            [act_button("✂️ استخراج صفحات", "f:pdf_extract_pages")],
            # 🖼️ عکس
            [
                act_button("🖼️ عکس به PDF", "f:img2pdf"),
                act_button("🔍 تایپ نوری (OCR)", "f:ocr"),
            ],
            [
                act_button("🖼️ PDF به عکس", "f:pdf2img"),
                act_button("🎛 تغییر اندازه", "f:resize"),
            ],
            [act_button("🗜️ فشرده‌سازی عکس", "f:compress_img")],
            # 📝 متن
            [
                act_button("🔢 شمارش کلمات", "f:wordcount"),
                act_button("🔢 شمارش عبارت", "f:count"),
            ],
            [act_button("🧹 حذف تکراری", "f:dedupe"), act_button("✂️ حذف فاصله", "f:trim")],
            [act_button("🔠 بزرگ", "f:upper"), act_button("🔡 کوچک", "f:lower")],
            [
                act_button("🔤 مرتب‌سازی خطوط", "f:sort_lines"),
                act_button("✏️ تصحیح حروف فارسی", "f:fix_persian"),
            ],
            [
                act_button("🔢 شماره‌گذاری خطوط", "f:add_numbers"),
                act_button("↩️ وارونه‌سازی متن", "f:reverse_text"),
            ],
            # 🔒 امنیت و مخفی‌سازی
            [
                act_button("🔒 قفل فایل", "f:archive_lock"),
                act_button("🔓 باز کردن قفل فایل", "f:archive_unlock"),
            ],
            [
                act_button("💧 واترمارک عکس", "f:img_watermark"),
                act_button("🕵️ متن مخفی", "f:steg_hide"),
            ],
            [act_button("👁 استخراج متن مخفی", "f:steg_reveal")],
            back_home(),
        ]
    )


#: ``callback_data`` prefix of a "run this tool on this stored file" button.
FILETOOL_PREFIX = "filetool:"


def filetool_data(action: str, ref: str) -> str | None:
    """Build ``filetool:<action>:<ref>`` when it fits the 64-byte limit.

    Both Telegram and Bale reject a ``callback_data`` longer than 64 bytes, and
    a platform file id easily exceeds it on its own — hence the check.

    Args:
        action: Tool id (``extract`` …) or ``tools`` to reopen the picker.
        ref: Handle of the stored file (an ``UploadedFile`` id).

    Returns:
        The ``callback_data``, or ``None`` when the button must be dropped.
    """
    data = f"{FILETOOL_PREFIX}{action}:{ref}"
    return data if len(data.encode("utf-8")) <= 64 else None


def file_tools_ikb(ref: str) -> dict:
    """Tool picker shown the moment a file arrives with no tool chosen yet.

    The first rows are the tools that make sense for any upload; ``🔙 بازگشت``
    leaves the picker for the full, sectioned tool menu, and the home row is
    always the last one.

    Args:
        ref: Handle of the stored file, embedded in every button.

    Returns:
        An ``InlineKeyboardMarkup`` with the fast-path tools plus navigation.
    """

    def tool(label: str, action: str) -> tuple[str, str] | None:
        data = filetool_data(action, ref)
        return (label, data) if data else None

    rows: list[list[tuple[str, str] | None]] = [
        [tool("📄 استخراج متن", "extract"), tool("📊 شمارش کلمات", "wordcount")],
        [tool("🔄 تبدیل", "convert"), tool("✂️ تقسیم", "split")],
        [tool("🔗 ادغام", "merge"), tool("🗜️ فشرده‌سازی", "compress")],
        [tool("🔍 OCR", "ocr"), nav_button("🔙 بازگشت", FILES)],
        [nav_button("🏠 منوی اصلی", HOME)],
    ]
    kept = [[button for button in row if button is not None] for row in rows]
    return build_inline_markup([row for row in kept if row])


def file_prompt_ikb() -> dict:
    """Back row for every message that waits for the user's file or text."""
    return build_inline_markup([[nav_button("🔙 بازگشت", FILES), nav_button("🏠 منو", HOME)]])


def after_result_ikb(action: str = "", ref: str = "") -> dict:
    """Row attached to a finished run: again, other tools, main menu.

    Args:
        action: The tool that just ran (enables ``🔁 دوباره``).
        ref: Handle of the file it ran on; a stale or oversized handle simply
            drops the button that needs it.

    Returns:
        An ``InlineKeyboardMarkup`` with one row of follow-up actions.
    """
    row: list[tuple[str, str]] = []
    again = filetool_data(action, ref) if action and ref else None
    if again:
        row.append(("🔁 دوباره", again))
    tools = filetool_data("tools", ref) if ref else None
    row.append(("📚 ابزارهای دیگه", tools or f"{NAV_PREFIX}{FILES}"))
    row.append(nav_button("🏠 منو", HOME))
    return build_inline_markup([row])


def wallet_ikb() -> dict:
    """Wallet section menu."""
    return build_inline_markup(
        [
            [act_button("👛 موجودی", "w:balance"), nav_button("📄 تراکنش‌ها", HISTORY)],
            [act_button("⬆️ شارژ کیف پول", "w:topup")],
            back_home(),
        ]
    )


def subscription_ikb() -> dict:
    """Subscription section menu."""
    return build_inline_markup(
        [
            [nav_button("📦 پلن‌ها", PLANS), nav_button("⭐ اشتراک من", MY_SUB)],
            [act_button("🛒 خرید / تمدید", "sub:buy")],
            [act_button("🚫 لغو اشتراک", "sub:cancel")],
            back_home(),
        ]
    )


def plans_ikb(plans: list[tuple[str, str]] | None = None) -> dict:
    """Plans screen: one buy button per plan plus a back row.

    Args:
        plans: ``(label, plan_code)`` pairs; defaults to a single hint row.

    Returns:
        An ``InlineKeyboardMarkup``.
    """
    rows: list[list[tuple[str, str]]] = []
    for label, code in plans or []:
        rows.append([act_button(label, f"buy:{code}")])
    rows.append(back_home())
    return build_inline_markup(rows)


def help_ikb() -> dict:
    """Help screen."""
    return build_inline_markup(
        [
            [
                act_button("📋 دستورهای پایه", "h:basic"),
                act_button("🧰 ابزار فایل", "h:files"),
            ],
            [
                act_button("💳 پرداخت و اشتراک", "h:sub"),
                act_button("👛 کیف پول", "h:wallet"),
            ],
            [nav_button("🩺 وضعیت سرویس‌ها", STATUS), nav_button("🏠 منوی اصلی", HOME)],
        ]
    )


def status_ikb() -> dict:
    """Status screen — refresh re-runs ``/status`` for the live report."""
    return build_inline_markup([[act_button("🔄 بروزرسانی", "h:status")], back_home()])


def about_ikb() -> dict:
    """About screen."""
    return build_inline_markup([[nav_button("❓ راهنما", HELP)], back_home()])


def history_ikb() -> dict:
    """Wallet history screen."""
    return build_inline_markup(
        [[nav_button("👛 کیف پول", WALLET), nav_button("📄 تراکنش‌ها", HISTORY)], back_home()]
    )


def my_subscription_ikb() -> dict:
    """Current-subscription screen."""
    return build_inline_markup(
        [[nav_button("📦 پلن‌ها", PLANS), nav_button("🛒 خرید", SUBS)], back_home()]
    )


#: screen -> builder, used by the navigation router.
SCREENS: dict[str, object] = {
    HOME: main_menu_ikb,
    AI: ai_ikb,
    FILES: files_ikb,
    WALLET: wallet_ikb,
    SUBS: subscription_ikb,
    PLANS: plans_ikb,
    HELP: help_ikb,
    STATUS: status_ikb,
    ABOUT: about_ikb,
    HISTORY: history_ikb,
    MY_SUB: my_subscription_ikb,
}


def keyboard_for(screen: str) -> dict | None:
    """Return the markup for a screen id.

    Args:
        screen: One of the screen constants.

    Returns:
        The markup, or ``None`` when the screen is unknown.
    """
    builder = SCREENS.get(screen)
    return builder() if callable(builder) else None
