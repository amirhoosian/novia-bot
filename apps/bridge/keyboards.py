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

import logging

from apps.platforms.bale import build_inline_markup
from config.feature_flags import FEATURE_FLAGS

logger = logging.getLogger(__name__)

#: ``callback_data`` prefix used by the navigation router.
NAV_PREFIX = "nav:"

#: Screen identifiers (also the ``callback_data`` suffix).
HOME = "home"
AI = "ai"
FILES = "files"
#: Tier-1 of the combined tools flow (AI vs. files category picker).
TOOLS = "tools"
#: Tier-2 submenus reached from :data:`TOOLS`.
AI_TOOLS = "ai_tools"
FILE_TOOLS = "file_tools"
#: The three file sub-categories reached from :data:`FILE_TOOLS`.
FILE_PDF = "file_pdf"
FILE_CONVERT = "file_convert"
FILE_PROJECT = "file_project"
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


#: The hard (reply) keyboard sent on ``/start`` while ``MENU_V2`` is off.
#: Kept byte-for-byte as the flag-off branch (and for clients whose keyboard
#: predates the rollout, so every legacy label still routes).
MENU_KEYBOARD: list[list[str]] = [
    ["📚 خدمات دانشجویی", "🤖 هوش مصنوعی"],
    ["💎 اشتراک من", "💰 کیف پول"],
    ["👤 حساب کاربری", "📩 پشتیبانی"],
    ["📋 تیکت‌های من", "ℹ️ راهنما"],
]

#: The ``MENU_V2`` reply keyboard — every regular user (product spec rows).
USER_MENU_KEYBOARD: list[list[str]] = [
    ["🛠️ ابزارهای هوش مصنوعی و فایل"],
    ["💳 کیف پول من", "📦 خرید اشتراک & پلن‌ها"],
    ["📩 پشتیبانی و تیکت", "👤 حساب کاربری"],
]

#: The combined AI + file tools row label (owned by *both* switches).
TOOLS_LABEL = "🛠️ ابزارهای هوش مصنوعی و فایل"

# Switch names, imported once so the keyboards never hardcode a string.
AI_KEY = "AI_ENABLED"
FILES_KEY = "FILE_TOOLS_ENABLED"
PAYMENTS_KEY = "PAYMENTS_ENABLED"

#: Reply-keyboard label → the switch that hides it ("" = never hidden).
SERVICE_LABELS: dict[str, str] = {
    "💳 کیف پول من": PAYMENTS_KEY,
    "📦 خرید اشتراک & پلن‌ها": PAYMENTS_KEY,
}

#: The labels the very first ``MENU_V2`` rollout used. A client whose keyboard
#: predates the relabel must keep navigating, so both generations are routed
#: (see :mod:`apps.bridge.menu`).
PREVIOUS_MENU_V2_LABELS: tuple[str, ...] = (
    "🤖 ابزارهای هوش مصنوعی",
    "📦 خرید اشتراک و پلن‌ها",
    "📩 پشتیبانی و ثبت تیکت",
)

#: Extra row prepended for admins only — the glass admin-panel trigger.
ADMIN_TRIGGER_LABEL = "⚙️ پنل مدیریت ارشد"
#: Trigger for the operational Admin panel (available to every Admin).
ADMIN_PANEL_LABEL = "🛠 پنل مدیریت"

#: Tier-1 category buttons of the combined tools flow.
AI_CATEGORY_LABEL = "🤖 ابزارها و دستیار هوش مصنوعی"
FILES_CATEGORY_LABEL = "📁 ابزارها و پردازش فایل"

#: The three file sub-categories.
FILE_PDF_CATEGORY = "📄 ابزارهای اختصاصی PDF"
FILE_CONVERT_CATEGORY = "🔄 تبدیل فرمت اسناد و اسلاید"
FILE_PROJECT_CATEGORY = "🛠️ ابزارهای پروژه‌ای و کاربردی"

#: Text sent together with the reply keyboard while ``MENU_V2`` is off.
MENU_INTRO = (
    "👇 دکمه‌های زیر همیشه در پایین صفحه در دسترس شما هستند:\n"
    "📩 پشتیبانی — پیام مستقیم به ادمین\n"
    "📋 تیکت‌های من — پیگیری پاسخ‌ها"
)

#: ``MENU_V2`` intro — explains the five keys and the admin trigger.
MENU_INTRO_V2 = (
    "👇 دکمه‌های زیر همیشه در پایین صفحه در دسترس شما هستند:\n"
    "🛠️ ابزارهای هوش مصنوعی و فایل — پرسش، خلاصه، ترجمه و ابزارهای فایل\n"
    "💳 کیف پول من و 📦 خرید اشتراک & پلن‌ها — موجودی، پلن‌ها و خرید\n"
    "📩 پشتیبانی و تیکت — پیام مستقیم به ادمین"
)

#: The universal close button: label + ``callback_data``.
CLOSE_LABEL = "❌ بستن"
CLOSE_DATA = "user:close"


def close_row() -> list[tuple[str, str]]:
    """The ``[❌ بستن]`` row every inline *panel* ends with.

    Returns:
        One row of ``(label, callback_data)`` pairs; the row is empty while
        ``PANEL_LIFECYCLE`` is off (the flag-off branch keeps screens
        byte-identical to the legacy layout).
    """
    if not FEATURE_FLAGS["PANEL_LIFECYCLE"]:
        # [DISABLED:PANEL_LIFECYCLE] no close action without the lifecycle.
        # Re-enable: FEATURE_PANEL_LIFECYCLE=true
        return []
    return [(CLOSE_LABEL, CLOSE_DATA)]


def with_close(rows: list[list[tuple[str, str]]]) -> list[list[tuple[str, str]]]:
    """Append the close row to a screen's button rows (no-op when off).

    Args:
        rows: The screen's own rows.

    Returns:
        ``rows`` plus the ``❌ بستن`` row.
    """
    extra = close_row()
    return [*rows, extra] if extra else rows


# ---------------------------------------------------------------------------
# Strict visibility policy
# ---------------------------------------------------------------------------
# A service the owner switched off must not leave a dead button behind: the
# button is removed from the rendered markup entirely, so a user never meets a
# "not available" popup. These helpers own that decision so the reply keyboard
# and every inline panel stay consistent.


def _service_of(label: str) -> str:
    """Return the service switch that governs a reply-keyboard label.

    The combined tools row covers **both** AI and files, so it survives while
    either is on and disappears only when both are hidden.

    Args:
        label: A reply-keyboard button label.

    Returns:
        The switch name, or ``""`` when the label is unconditional.
    """
    from apps.core import bot_settings

    if label == TOOLS_LABEL:
        if ai_buttons_hidden():
            # FREE_TIER: the row is a file-tools entry and nothing else — AI
            # may never be reached through it, so only the file switch owns it
            # (the owner exemption then applies exactly like any file row).
            return "" if bot_settings.service_visible(FILES_KEY) else FILES_KEY
        ai_on = bot_settings.service_visible(AI_KEY)
        files_on = bot_settings.service_visible(FILES_KEY)
        return "" if ai_on or files_on else AI_KEY
    return SERVICE_LABELS.get(label, "")


#: ``callback_data`` shapes that start an AI flow: chat, summary, translate
#: and reset (``act:ai:…``), both AI screens (``nav:ai`` / ``nav:ai_tools``)
#: and the vision/OCR tools (``act:f:ocr`` — they run through the file-tool
#: dispatcher but are AI calls all the same).
_AI_CALLBACK_PREFIXES: tuple[str, ...] = ("act:ai:", "nav:ai", "act:f:ocr")


def ai_buttons_hidden() -> bool:
    """Whether every AI button must be absent from the rendered menus.

    ``FREE_TIER`` is the deployment posture of a free-tier bot: the AI entry
    points (chat, summary, translate, vision/OCR) leave **every** menu with no
    owner exemption, so a button leading nowhere is never offered. The
    ``/ask``-style commands themselves are untouched — only the menus are.

    Returns:
        ``True`` when no AI button may be rendered.
    """
    return FEATURE_FLAGS["FREE_TIER"]


def drop_ai_buttons(rows: list[list[tuple[str, str]]]) -> list[list[tuple[str, str]]]:
    """Strip every AI button (and any row emptied by that) from ``rows``.

    The keyboards that do not otherwise prune (``ai_ikb``, ``files_ikb`` …)
    still have to honour ``FREE_TIER``, so they call this directly.

    Args:
        rows: Inline button rows.

    Returns:
        The rows without AI entry points; unchanged while ``FREE_TIER`` is off.
    """
    if not ai_buttons_hidden():
        return rows
    kept = [
        [(label, data) for label, data in row if not data.startswith(_AI_CALLBACK_PREFIXES)]
        for row in rows
    ]
    return [row for row in kept if row]


def _balance(rows: list[list[str]]) -> list[list[str]]:
    """Keep the grid tidy after hiding without disturbing the spec layout.

    Hiding a label can leave a row with a single button (which Telegram renders
    full width). That is already balanced, so the row structure is preserved
    as-is; only rows that lost *every* button were already dropped by the
    caller. Re-packing would silently reorder the owner's admin trigger row, so
    the rows are returned unchanged apart from being copied.

    Args:
        rows: Rows after hiding (no empty rows).

    Returns:
        The same rows, each copied.
    """
    return [list(row) for row in rows]


def prune_rows(
    rows: list[list[str]], *, user_id: str = "", platform: str | None = None
) -> list[list[str]]:
    """Drop the reply-keyboard labels whose service is hidden.

    Args:
        rows: Rows as defined in :data:`USER_MENU_KEYBOARD`.
        user_id: Viewer id — the owner keeps every row so a hidden service can
            always be turned back on from the panel.
        platform: Platform name for the owner lookup.

    Returns:
        The rows to render: hidden labels removed, emptied rows dropped and the
        survivors re-balanced.
    """
    from apps.core import bot_settings

    if not FEATURE_FLAGS["SERVICE_TOGGLES"]:
        # [DISABLED:SERVICE_TOGGLES] every row stays visible.
        # Re-enable: FEATURE_SERVICE_TOGGLES=true
        return [list(row) for row in rows]
    kept: list[list[str]] = []
    for row in rows:
        visible = []
        for label in row:
            service = _service_of(label)
            if service and not bot_settings.service_visible(
                service, user_id=user_id, platform=platform
            ):
                continue
            visible.append(label)
        if visible:
            kept.append(visible)
    return _balance(kept)


#: ``callback_data`` prefixes that each service switch owns ("" = always shown).
_INLINE_SERVICE_PREFIXES: dict[str, str] = {
    "nav:ai": AI_KEY,
    "ai:": AI_KEY,
    "nav:files": FILES_KEY,
    "f:": FILES_KEY,
    "nav:wallet": PAYMENTS_KEY,
    "nav:subs": PAYMENTS_KEY,
    "nav:plans": PAYMENTS_KEY,
    "w:": PAYMENTS_KEY,
    "s:": PAYMENTS_KEY,
}


def _inline_service(data: str) -> str:
    """Return the switch governing one inline ``callback_data``.

    Args:
        data: Raw ``callback_data``.

    Returns:
        The switch name, or ``""`` when the button is unconditional (help,
        about, close, back, status …).
    """
    if not FEATURE_FLAGS["SERVICE_TOGGLES"]:
        return ""
    for prefix, service in _INLINE_SERVICE_PREFIXES.items():
        if data.startswith(prefix):
            return service
    return ""


def prune_inline(
    rows: list[list[tuple[str, str]]],
    *,
    user_id: str = "",
    platform: str | None = None,
) -> list[list[tuple[str, str]]]:
    """Drop inline buttons (and now-empty rows) whose service is hidden.

    Args:
        rows: Inline button rows.
        user_id: Viewer id (the owner keeps everything).
        platform: Platform name for the owner lookup.

    Returns:
        The rows to render, with hidden buttons removed and any row that lost
        every button dropped as well.
    """
    from apps.core import bot_settings

    # FREE_TIER is checked first and unconditionally: an AI button never
    # renders, owner or not, and it must vanish even when the per-service
    # switches are switched off entirely.
    rows = drop_ai_buttons(rows)
    if not FEATURE_FLAGS["SERVICE_TOGGLES"]:
        # [DISABLED:SERVICE_TOGGLES] every button stays visible.
        # Re-enable: FEATURE_SERVICE_TOGGLES=true
        return rows
    out: list[list[tuple[str, str]]] = []
    for row in rows:
        keep = [
            (label, data)
            for label, data in row
            if not _inline_service(data)
            or bot_settings.service_visible(
                _inline_service(data), user_id=user_id, platform=platform
            )
        ]
        if keep:
            out.append(keep)
    return out


def _is_admin(user_id: str, platform: str) -> bool:
    """Whether the reply keyboard of this user must carry the admin trigger.

    Args:
        user_id: Caller id.
        platform: Platform name.

    Returns:
        ``True`` for the owner and any sub-admin (a sub-admin pressing the
        trigger gets the legacy admin menu; the glass panel itself stays
        owner-only through ``handle_panel_callback``).
    """
    if not FEATURE_FLAGS["ADMIN_PANEL"]:
        return False
    try:
        from apps.adminpanel.services import AdminService

        return bool(AdminService.is_admin(str(user_id), platform=platform))
    except Exception:  # pragma: no cover - a lookup failure must not leak UI
        logger.debug("Admin lookup failed for the reply keyboard", exc_info=True)
        return False


def menu_keyboard_for(user_id: str, platform: str) -> list[list[str]]:
    """Build the persistent reply keyboard for one user (dynamic RBAC).

    Args:
        user_id: Caller id.
        platform: Platform name.

    Returns:
        The ``MENU_V2`` rows — plus the owner/admin ``⚙️ پنل مدیریت ارشد``
        row as the **top** row (product spec: an exclusive first row for the
        owner / super-admin); the legacy keyboard while ``MENU_V2`` is off.
    """
    if not FEATURE_FLAGS["MENU_V2"]:
        # [DISABLED:MENU_V2] the four-row legacy keyboard.
        # Re-enable: FEATURE_MENU_V2=true
        return [list(row) for row in MENU_KEYBOARD]
    rows = [list(row) for row in USER_MENU_KEYBOARD]
    if _is_admin(user_id, platform):
        from apps.core.permissions import is_main_admin

        if is_main_admin(user_id, platform):
            rows.insert(0, [ADMIN_TRIGGER_LABEL])
            rows.insert(1, [ADMIN_PANEL_LABEL])
        else:
            # Sub-admin: only the operational panel trigger at the top
            rows.insert(0, [ADMIN_PANEL_LABEL])
    # Strict visibility: rows whose service is switched off never reach the
    # chat at all (the owner keeps everything so they can re-enable them).
    return prune_rows(rows, user_id=user_id, platform=platform)


#: Greeting for the main owner (``OWNER_ID`` / ``<PLATFORM>_ADMIN_USER_ID``).
GREET_OWNER = "درود و خوش‌آمدید پادشاه من! 👑"

#: Greeting for a sub-admin.
GREET_ADMIN = "درود و خوش‌آمدید ادمین گرامی 🌹"

#: Greeting for a regular user — button-first, never mentions a slash command.
GREET_USER = (
    "سلام و خوش‌آمدید به نویدیا 🤍\n\n"
    "من دستیار هوشمند شما هستم و کارهای زیر را برایتان انجام می‌دهم:\n\n"
    "🛠️ ابزارهای هوش مصنوعی و فایل — پرسش، خلاصه‌سازی، ترجمه و کار با فایل‌ها\n"
    "💳 کیف پول من — مشاهده موجودی و شارژ حساب\n"
    "📦 خرید اشتراک و پلن‌ها — انتخاب و فعال‌سازی پلن\n"
    "📩 پشتیبانی و تیکت — ارتباط مستقیم با تیم پشتیبانی\n"
    "👤 حساب کاربری — شناسه، نقش، اشتراک و امتیازهای شما\n\n"
    "همه‌چیز فقط با دکمه‌های زیر در دسترس است؛ کافیست روی هر دکمه بزنید 🌟"
)


def greeting_for(user_id: str, platform: str) -> str:
    """Return the role-appropriate greeting for a user.

    Args:
        user_id: Viewer id.
        platform: Platform name for the role lookup.

    Returns:
        :data:`GREET_OWNER` for the main owner, :data:`GREET_ADMIN` for a
        sub-admin and :data:`GREET_USER` for everyone else.
    """
    try:
        from apps.core.permissions import is_main_admin

        if is_main_admin(str(user_id), platform):
            return GREET_OWNER
        from apps.adminpanel.services import AdminService

        if AdminService.is_admin(str(user_id), platform=platform):
            return GREET_ADMIN
    except Exception:  # pragma: no cover - a lookup failure greets as a user
        logger.debug("Role lookup failed for the greeting", exc_info=True)
    return GREET_USER


def menu_intro() -> str:
    """The one-line explanation sent with the reply keyboard.

    Returns:
        The ``MENU_V2`` intro, or the legacy text while the flag is off.
    """
    if not FEATURE_FLAGS["MENU_V2"]:
        # [DISABLED:MENU_V2] legacy intro text.
        # Re-enable: FEATURE_MENU_V2=true
        return MENU_INTRO
    return MENU_INTRO_V2


def menu_labels() -> list[str]:
    """Every label of the hard main menu (flat order).

    Covers the ``MENU_V2`` rows, the admin trigger and the legacy labels —
    a client whose keyboard predates the rollout must keep navigating (and
    support's ``is_navigation`` must recognise a pressed key as navigation).

    Returns:
        The Persian button labels the user can tap.
    """
    labels = [label for row in USER_MENU_KEYBOARD for label in row]
    labels.append(ADMIN_TRIGGER_LABEL)
    labels.append(ADMIN_PANEL_LABEL)
    # The history entry lives on the account card, not the reply keyboard, but
    # it must still be recognised as navigation (never mistaken for a ticket).
    # Imported lazily: ``history`` builds keyboards of its own, so a top-level
    # import here would be circular.
    from .history import HISTORY_LABEL

    labels.append(HISTORY_LABEL)
    labels += list(PREVIOUS_MENU_V2_LABELS)
    labels += [label for row in MENU_KEYBOARD for label in row]
    return labels


def main_menu_ikb(*, user_id: str = "", platform: str | None = None) -> dict:
    """Main menu shown after /start and on the home screen.

    Args:
        user_id: Viewer id, so the owner keeps buttons for services they have
            switched off (otherwise nobody could turn them back on).
        platform: Platform name for the owner lookup.

    Returns:
        An ``InlineKeyboardMarkup`` with the main sections. Sections whose
        service is hidden are absent — never rendered as a dead button.
    """
    return build_inline_markup(
        prune_inline(
            with_close(
                [
                    [nav_button("🤖 هوش مصنوعی", AI), nav_button("🧰 ابزار فایل", FILES)],
                    [nav_button("👛 کیف پول", WALLET), nav_button("⭐ اشتراک", SUBS)],
                    [nav_button("❓ راهنما", HELP), nav_button("ℹ️ درباره", ABOUT)],
                ]
            ),
            user_id=user_id,
            platform=platform,
        )
    )


def account_ikb() -> dict:
    """Keyboard of the ``👤 حساب کاربری`` card (history + the two money rows).

    Returns:
        An ``InlineKeyboardMarkup`` whose rows are pruned by the active service
        switches, so a hidden service leaves no dead button behind.
    """
    from .history import HISTORY_LABEL

    return build_inline_markup(
        prune_inline(
            with_close(
                [
                    [(HISTORY_LABEL, "act:history")],
                    [nav_button("👛 کیف پول", WALLET), nav_button("⭐ اشتراک", SUBS)],
                    back_home(),
                ]
            )
        )
    )


def ai_answer_ikb() -> dict:
    """Keyboard attached to every AI answer (reset + way back home)."""
    return build_inline_markup(
        drop_ai_buttons(
            [
                [act_button("♻️ پاک کردن چت", "ai:reset")],
                back_home(),
            ]
        )
    )


def tools_ikb(*, user_id: str = "", platform: str | None = None) -> dict:
    """Tier-1 of the tools flow: only the two categories, plus close.

    The old flow dropped the user straight into a 30-button file menu, which
    buried every other control. This screen is deliberately tiny: one row per
    category and nothing else, so the inline menu stays compact.

    A category whose service is switched off is **hidden entirely** (strict
    visibility) rather than shown as a button that refuses.

    Args:
        user_id: Viewer id, so the owner keeps a disabled category visible.
        platform: Platform name for the owner lookup.

    Returns:
        An ``InlineKeyboardMarkup`` with the enabled categories only.
    """
    rows: list[list[tuple[str, str]]] = []
    if _service_shown(AI_KEY, user_id=user_id, platform=platform):
        rows.append([nav_button(AI_CATEGORY_LABEL, AI_TOOLS)])
    if _service_shown(FILES_KEY, user_id=user_id, platform=platform):
        rows.append([nav_button(FILES_CATEGORY_LABEL, FILE_TOOLS)])
    rows.append([(CLOSE_LABEL, CLOSE_DATA)])
    return build_inline_markup(rows)


def ai_tools_ikb(*, user_id: str = "", platform: str | None = None) -> dict:
    """Tier-2 submenu of the AI category.

    Args:
        user_id: Viewer id.
        platform: Platform name.

    Returns:
        The chat / vision actions plus the way back to :data:`TOOLS`.
    """
    return build_inline_markup(
        prune_inline(
            [
                [act_button("💬 چت و گفتگو با هوش مصنوعی", "ai:ask")],
                [act_button("📷 استخراج متن / دیداری (Vision)", "f:ocr")],
                [back_to_tools()],
            ],
            user_id=user_id,
            platform=platform,
        )
    )


def file_category_ikb(*, user_id: str = "", platform: str | None = None) -> dict:
    """Tier-2 of the file category: the three category buttons.

    The file suite is large enough that a flat list buries everything, so this
    level only offers the three groups; each opens its own screen.

    Args:
        user_id: Viewer id.
        platform: Platform name.

    Returns:
        The three file-category buttons plus the way back.
    """
    return build_inline_markup(
        [
            [nav_button(FILE_PDF_CATEGORY, FILE_PDF)],
            [nav_button(FILE_CONVERT_CATEGORY, FILE_CONVERT)],
            [nav_button(FILE_PROJECT_CATEGORY, FILE_PROJECT)],
            [back_to_tools()],
        ]
    )


def file_pdf_ikb() -> dict:
    """The dedicated PDF tools (merge, pages, images, compress, protect)."""
    return build_inline_markup(
        with_close(
            [
                [
                    act_button("🔗 ادغام PDFها", "f:merge"),
                    act_button("✂️ جداسازی/حذف صفحات", "f:pdf_delete_pages"),
                ],
                [
                    act_button("🖼️ تبدیل PDF به عکس", "f:pdf2img"),
                    act_button("🖼️ تبدیل عکس‌ها به PDF", "f:img2pdf"),
                ],
                [
                    act_button("📉 فشرده‌سازی/کاهش حجم PDF", "f:compress"),
                    act_button("🔄 چرخاندن صفحات", "f:pdf_rotate"),
                ],
                [
                    act_button("🔐 رمزگذاری", "f:pdf_lock"),
                    act_button("🔓 بازکردن رمز PDF", "f:pdf_unlock"),
                ],
                [act_button("📑 اضافه کردن شماره صفحه & واترمارک", "f:pdf_watermark")],
                [back_to_file_category()],
            ]
        )
    )


def file_convert_ikb() -> dict:
    """The document/slide conversion group (Word, PowerPoint, OCR, images)."""
    return build_inline_markup(
        drop_ai_buttons(
            with_close(
                [
                    [act_button("Word ↔ PDF", "f:convert")],
                    [act_button("PowerPoint (.pptx) ↔ PDF", "f:convert")],
                    [act_button("📝 استخراج متن (OCR فارسی) به TXT", "f:ocr")],
                    [act_button("🖼️ استخراج تصاویر داخل PDF", "f:pdf_images")],
                    [back_to_file_category()],
                ]
            )
        )
    )


def file_project_ikb() -> dict:
    """The practical project group (repair, corrupt, ZIP, rename)."""
    return build_inline_markup(
        with_close(
            [
                [
                    act_button("🛠️ ترمیم فایل آسیب‌دیده", "f:repair"),
                    act_button("💥 خراب‌کننده فایل (تمدید ددلاین)", "f:corrupt"),
                ],
                [act_button("📁 ساخت پوشه پروژه + README & .gitignore", "f:project")],
                [
                    act_button("🗜️ فشرده‌سازی ZIP", "f:zip"),
                    act_button("📂 استخراج ZIP", "f:unzip"),
                ],
                [act_button("🏷️ تغییر نام دسته‌جمعی فایل‌ها", "f:batch_rename")],
                [back_to_file_category()],
            ]
        )
    )


def back_to_file_category() -> tuple[str, str]:
    """The «back to the file categories» row of the three file submenus."""
    return nav_button("🔙 بازگشت به دسته‌بندی فایل", FILE_TOOLS)


def back_to_tools() -> tuple[str, str]:
    """The «back to the category picker» row of both tier-2 submenus."""
    return nav_button("🔙 بازگشت به انتخاب ابزارها", TOOLS)


def _service_shown(key: str, *, user_id: str = "", platform: str | None = None) -> bool:
    """Whether a category may be rendered for this viewer.

    Args:
        key: The service switch name.
        user_id: Viewer id.
        platform: Platform name.

    Returns:
        ``True`` when the category button may be rendered.
    """
    from apps.core import bot_settings

    if key == AI_KEY and ai_buttons_hidden():
        # FREE_TIER: the AI category never renders — not even for the owner,
        # who must not be offered a category that has no buttons inside it.
        return False
    return bool(bot_settings.service_visible(key, user_id=user_id, platform=platform))


def ai_ikb() -> dict:
    """AI section menu."""
    return build_inline_markup(
        drop_ai_buttons(
            with_close(
                [
                    [
                        act_button("💬 پرسش از هوش مصنوعی", "ai:ask"),
                        act_button("📝 خلاصه‌سازی", "ai:summarize"),
                    ],
                    [
                        act_button("🌐 ترجمه", "ai:translate"),
                        act_button("♻️ پاک کردن چت", "ai:reset"),
                    ],
                    [nav_button("🩺 وضعیت سرویس‌ها", STATUS)],
                    back_home(),
                ]
            )
        )
    )


def files_ikb() -> dict:
    """Offline file-tools menu, grouped by section (PDF / images / text).

    The row order mirrors the section headers of the screen text
    (:mod:`apps.bridge.nav`), so the message and the keyboard read the same
    way. Every label here is one of :data:`apps.files.commands.MENU_LABELS`
    exactly once — ``test_every_menu_label_matches_the_keyboard`` enforces it.

    The last "🛠 ابزارهای ویژه" row (🔥 خراب‌کردن / 🩹 ترمیم) is only built
    while ``FILE_TOOLS_SUITE`` is on.

    Returns:
        An ``InlineKeyboardMarkup`` with all the offline tools plus home.
    """
    rows: list[list[tuple[str, str]]] = [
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
    ]
    if FEATURE_FLAGS["FILE_TOOLS_SUITE"]:
        # 🛠 ابزارهای ویژه
        rows.append(
            [
                act_button("🔥 خراب‌کردن فایل", "f:corrupt"),
                act_button("🩹 ترمیم فایل", "f:repair"),
            ]
        )
    rows.append(back_home())
    return build_inline_markup(with_close(drop_ai_buttons(rows)))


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


def file_tools_ikb(ref: str, mime_type: str = "", filename: str = "") -> dict:
    """Tool picker shown the moment a file arrives with no tool chosen yet.

    The first rows are the tools that make sense for any upload; ``🔙 بازگشت``
    leaves the picker for the full, sectioned tool menu, and the home row is
    always the last one. For ZIP files, the UNZIP tool is offered.

    Args:
        ref: Handle of the stored file, embedded in every button.
        mime_type: MIME type of the file (optional, used to offer relevant tools).
        filename: Original file name (optional, used to offer relevant tools).

    Returns:
        An ``InlineKeyboardMarkup`` with the fast-path tools plus navigation.
    """

    def tool(label: str, action: str) -> tuple[str, str] | None:
        data = filetool_data(action, ref)
        return (label, data) if data else None

    # Detect if the file is a ZIP archive
    is_zip = mime_type == "application/zip" or (filename and filename.lower().endswith(".zip"))

    rows: list[list[tuple[str, str] | None]] = [
        [tool("📄 استخراج متن", "extract"), tool("📊 شمارش کلمات", "wordcount")],
        [tool("🔄 تبدیل", "convert"), tool("✂️ تقسیم", "split")],
        [tool("🔗 ادغام", "merge"), tool("🗜️ فشرده‌سازی", "compress")],
        [tool("🔍 OCR", "ocr"), nav_button("🔙 بازگشت", FILES)],
        [nav_button("🏠 منوی اصلی", HOME)],
    ]
    # For ZIP files, add UNZIP as a fast-path tool
    if is_zip:
        rows.insert(1, [tool("📂 استخراج ZIP", "unzip"), tool("🗜️ فشرده‌سازی ZIP", "zip")])
    kept = [[button for button in row if button is not None] for row in rows]
    return build_inline_markup(with_close([row for row in kept if row]))


def file_prompt_ikb() -> dict:
    """Back row for every message that waits for the user's file or text."""
    return build_inline_markup(
        with_close([[nav_button("🔙 بازگشت", FILES), nav_button("🏠 منو", HOME)]])
    )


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
    return build_inline_markup(with_close([row]))


def wallet_ikb() -> dict:
    """Wallet section menu."""
    return build_inline_markup(
        with_close(
            [
                [act_button("👛 موجودی", "w:balance"), nav_button("📄 تراکنش‌ها", HISTORY)],
                [act_button("⬆️ شارژ کیف پول", "w:topup")],
                back_home(),
            ]
        )
    )


def subscription_ikb() -> dict:
    """Subscription section menu."""
    return build_inline_markup(
        with_close(
            [
                [nav_button("📦 پلن‌ها", PLANS), nav_button("⭐ اشتراک من", MY_SUB)],
                [act_button("🛒 خرید / تمدید", "sub:buy")],
                [act_button("🚫 لغو اشتراک", "sub:cancel")],
                back_home(),
            ]
        )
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
    return build_inline_markup(with_close(rows))


def help_ikb() -> dict:
    """Help screen."""
    return build_inline_markup(
        with_close(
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
    )


def status_ikb() -> dict:
    """Status screen — refresh re-runs ``/status`` for the live report."""
    return build_inline_markup(with_close([[act_button("🔄 بروزرسانی", "h:status")], back_home()]))


def about_ikb() -> dict:
    """About screen."""
    return build_inline_markup(with_close([[nav_button("❓ راهنما", HELP)], back_home()]))


def history_ikb() -> dict:
    """Wallet history screen."""
    return build_inline_markup(
        with_close(
            [[nav_button("👛 کیف پول", WALLET), nav_button("📄 تراکنش‌ها", HISTORY)], back_home()]
        )
    )


def my_subscription_ikb() -> dict:
    """Current-subscription screen."""
    return build_inline_markup(
        with_close([[nav_button("📦 پلن‌ها", PLANS), nav_button("🛒 خرید", SUBS)], back_home()])
    )


#: screen -> builder, used by the navigation router.
SCREENS: dict[str, object] = {
    HOME: main_menu_ikb,
    AI: ai_ikb,
    FILES: files_ikb,
    TOOLS: tools_ikb,
    AI_TOOLS: ai_tools_ikb,
    FILE_TOOLS: file_category_ikb,
    FILE_PDF: file_pdf_ikb,
    FILE_CONVERT: file_convert_ikb,
    FILE_PROJECT: file_project_ikb,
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
