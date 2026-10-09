"""The owner's native inline admin panel — ``/admin`` with glass buttons only.

``/admin`` answers the main admin with a six-section inline menu; every press
is routed by the single :func:`handle_panel_callback` bound to the
:data:`PANEL_PREFIX` prefix (wired up at import time by
:mod:`apps.adminpanel.callbacks`, which the bridge webhook already loads).

Navigation **edits the message in place** whenever the press carries a
``message_id`` and falls back to a fresh inline message otherwise, so the
chat stays clean and every screen ends with ``[◀️ بازگشت] → adm:home``.

WebApp parity: revenue statistics, gateway + card-to-card, the AI key pool,
the CRM (balance / gift subscription), the error health report and the log
channel. Every mutation writes an :class:`~apps.adminpanel.models.AdminAuditLog`
row (nothing mutates unlogged) and the whole panel is owner-only: a
non-owner press is answered with :data:`apps.adminpanel.rbac.DENIED` as an
alert and nothing else happens.

The pending-prompt store (:data:`_PENDING`) is **in memory** — one
``platform:user`` key, cleared on process restart. That is acceptable: it is
an owner-only convenience for the AI key, user id or channel id typed right
after the button that armed the prompt.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

from django.utils import timezone

from apps.bridge.callbacks import register_callback
from apps.core.permissions import is_main_admin
from config.feature_flags import FEATURE_FLAGS

from .rbac import DENIED

logger = logging.getLogger(__name__)

#: callback_data prefix routed to this panel (one handler for every section).
PANEL_PREFIX = "adm:"

#: Pending prompt states an ``adm:`` button can arm (one per owner/platform).
PROMPT_AI_KEY = "ai_key"
PROMPT_CRM_USER = "crm_user"
PROMPT_LOG_CHANNEL = "log_channel"
#: Reply armed with ``adm:join:set`` — the official channel ref.
PROMPT_JOIN_CHANNEL = "join_channel"

#: Fixed Persian reason attached to every audit row written from this panel.
AUDIT_REASON = "تغییر از پنل اینلاین /admin"

#: Shown (as an alert) when a whole section is behind a flag that is off.
SECTION_DISABLED = "بخش غیرفعال است."

#: Shown (as an alert) for an unknown ``adm:`` token.
INVALID_SECTION = "بخش نامعتبر است."

#: Reply armed with ``adm:ai:add`` — the format of the expected next message.
ADD_KEY_PROMPT = "کلید API را در پیام بعدی بفرستید (فرمت: کلید)"

#: Reply armed with ``adm:crm:find``.
CRM_FIND_PROMPT = "آیدی عددی کاربر را در پیام بعدی بفرستید"

#: Reply armed with ``adm:logs:set`` (the leading LRM keeps the minus visible).
LOG_SET_PROMPT = "شناسه کانال (مثل ‎-100123456789) را در پیام بعدی بفرستید"

#: Answer for an empty prompt message (the state is kept — a typo is not a cancel).
EMPTY_TEXT_REPLY = "❌ متن خالی است."

#: Toast answered by ``adm:health:clean``.
HEALTH_CLEAN_TOAST = "✅ لاگ‌ها پاک شد"

#: Prompt state armed while the owner types the id of a new admin.
PROMPT_ADMIN_ADD = "admin_add"

#: Section head → feature flag gating it.
SECTION_FLAGS: dict[str, str] = {
    "gateway": "BILLING",
    "ai": "AI_GATEWAY",
    "crm": "BILLING",
    "health": "ERROR_MONITOR",
    "logs": "LOGS",
}

#: Gateway id → the label shown in the panel.
GATEWAY_LABELS: dict[str, str] = {
    "zarinpal": "زرین‌پال",
    "idpay": "آیدی‌پی",
    "": "خاموش — فقط کارت به کارت",
}

#: The menu entries: exact label → callback token (WebApp parity).
MENU_ITEMS: tuple[tuple[str, str], ...] = (
    ("📊 آمار و گزارشات مالی", "stats"),
    ("🛡 مدیریت ادمین‌ها", "admins"),
    ("💳 مدیریت درگاه‌ها و کارت‌ها", "gateway"),
    ("🤖 مدیریت کلیدهای AI", "ai"),
    ("👥 مدیریت کاربران و CRM", "crm"),
    ("🩺 سلامت سیستم و خطاها", "health"),
    ("📢 تنظیمات کانال لاگ", "logs"),
)

#: The owner-only runtime switches. Hidden from every lower-tier admin under
#: the strict visibility policy (they are not even rendered, not disabled).
OWNER_ONLY_ITEMS: tuple[tuple[str, str], ...] = (
    ("🔴 خاموش‌کردن کل ربات", "bot:toggle"),
    ("🤖 فعال/غیرفعال هوش مصنوعی", "svc:AI_ENABLED"),
    ("🧰 فعال/غیرفعال ابزار فایل", "svc:FILE_TOOLS_ENABLED"),
    ("💳 فعال/غیرفعال پرداخت‌ها", "svc:PAYMENTS_ENABLED"),
    ("🎯 مسیریابی تیکت به ادمین مشخص", "sup:routing"),
    ("📢 عضویت اجباری کانال", "join:toggle"),
    ("✏️ تنظیم کانال رسمی", "join:set"),
)

#: One pending prompt per ``platform:user`` (in-memory; cleared on restart).
_PENDING: dict[str, str] = {}

_BACK_LABEL = "◀️ بازگشت"
_CLOSE_LABEL = "❌ بستن"


@dataclass
class _Screen:
    """One panel screen: body, glass buttons and the answer for the press.

    Attributes:
        text: Message body to render.
        buttons: Rows of ``(label, callback_data)`` pairs.
        toast: Text answered to the press (``""`` clears the spinner only).
        alert: When set, answer this as a modal alert and render nothing.
    """

    text: str = ""
    buttons: list[list[tuple[str, str]]] = field(default_factory=list)
    toast: str = ""
    alert: str = ""


def _close_row() -> list[tuple[str, str]]:
    """The ``[❌ بستن] -> adm:close`` button row every panel screen carries.

    Returns:
        One row (a list of pairs), or an empty list while ``PANEL_LIFECYCLE``
        is off (the flag-off layout stays byte-identical to the legacy panel).
    """
    if not FEATURE_FLAGS["PANEL_LIFECYCLE"]:
        # [DISABLED:PANEL_LIFECYCLE] no close action without the lifecycle.
        # Re-enable: FEATURE_PANEL_LIFECYCLE=true
        return []
    return [(_CLOSE_LABEL, f"{PANEL_PREFIX}close")]


def _with_back(rows: list[list[tuple[str, str]]]) -> list[list[tuple[str, str]]]:
    """Append the ``[◀️ بازگشت] -> adm:home`` row every screen must end with.

    Args:
        rows: The screen's own button rows.

    Returns:
        ``rows`` plus the close row (when on) and the back row; back stays
        last, close sits right before it.
    """
    close = _close_row()
    back = [(_BACK_LABEL, f"{PANEL_PREFIX}home")]
    return [*rows, close, back] if close else [*rows, back]


def _with_notice(text: str, note: str) -> str:
    """Prepend a ``✅``/``❌`` line to a screen body.

    Args:
        text: The screen body.
        note: Optional notice line (empty keeps ``text`` untouched).

    Returns:
        The body, optionally prefixed by the notice and a blank line.
    """
    return f"{note}\n\n{text}" if note else text


def panel_text() -> str:
    """Return the header of the main menu screen.

    Returns:
        The Persian header: title plus the one-line glass-button hint.
    """
    return (
        "👑 پنل مدیریت ارشد\n"
        "━━━━━━━━━━━━━━━━━\n"
        "همه بخش‌ها با دکمه‌های شیشه‌ای زیر قابل کنترل‌اند؛ دکمهٔ بازگشت شما را "
        "به همین صفحه برمی‌گرداند."
    )


def panel_menu_buttons(*, user_id: str = "", platform: str = "") -> list[list[tuple[str, str]]]:
    """Return the six-section main menu as glass buttons (one row each).

    Args:
        user_id: Viewer id. The global kill switch and the per-service toggles
            are appended **only** for the main owner — a sub-admin never sees
            them rendered (strict visibility, not a disabled button).
        platform: Platform name for the owner lookup.

    Returns:
        Rows of ``(label, callback_data)`` pairs with the exact mission labels,
        the owner-only switch rows when applicable, plus the ``❌ بستن`` row
        while ``PANEL_LIFECYCLE`` is on.
    """
    rows = [[(label, f"{PANEL_PREFIX}{token}")] for label, token in MENU_ITEMS]
    if FEATURE_FLAGS["SERVICE_TOGGLES"] and _is_owner(user_id, platform):
        for label, token in OWNER_ONLY_ITEMS:
            rows.append([(_switch_label(label, token), f"{PANEL_PREFIX}{token}")])
    close = _close_row()
    return [*rows, close] if close else rows


def _is_owner(user_id: str, platform: str) -> bool:
    """Whether the viewer is the main owner (the only role that sees the switches).

    Args:
        user_id: Viewer id.
        platform: Platform name.

    Returns:
        ``True`` only for the configured main admin.
    """
    if not user_id:
        return False
    try:
        return bool(is_main_admin(str(user_id), platform or None))
    except Exception:  # pragma: no cover - defensive, hides the row on doubt
        return False


def _switch_label(label: str, token: str) -> str:
    """Return the switch label reflecting its current on/off state.

    Args:
        label: Base label from :data:`OWNER_ONLY_ITEMS`.
        token: Callback token (``bot:toggle`` or ``svc:<KEY>``).

    Returns:
        The label with a live ✅/❌ marker so the owner sees the state without
        opening anything.
    """
    from apps.core import bot_settings

    try:
        if token == "bot:toggle":
            on = bot_settings.bot_enabled()
        elif token.startswith("svc:"):
            on = bot_settings.service_on(token.split(":", 1)[1])
        elif token == "sup:routing":
            from apps.support.commands import routing_enabled

            on = routing_enabled()
        elif token in {"join:toggle", "join:set"}:
            on = _channel_gate_on()
    except Exception:  # pragma: no cover - store failure shows the neutral mark
        return label
    return f"{label} — {'✅ فعال' if on else '❌ غیرفعال'}"


def _channel_gate_on() -> bool:
    """Whether the mandatory-channel gate is currently enforced."""
    from apps.bridge import join_gate

    try:
        return bool(join_gate.enabled())
    except Exception:  # pragma: no cover - join_gate guards every read
        return False


def register() -> None:
    """Bind the ``adm:`` prefix to :func:`handle_panel_callback` (idempotent)."""
    register_callback(PANEL_PREFIX, handle_panel_callback)


# --- connector helpers ------------------------------------------------------


def _connector(platform: str):
    """Return the platform connector (resolved at call time for patching).

    Args:
        platform: Platform name.

    Returns:
        The connector instance (``get_connector``).
    """
    from apps.platforms.registry import get_connector

    return get_connector(platform)


def _answer(platform: str, callback_query_id: str, text: str, *, show_alert: bool = False) -> None:
    """Acknowledge one press (never raises — a lost toast must not break routing).

    Args:
        platform: Platform name.
        callback_query_id: Press to answer.
        text: Toast text (``""`` merely clears the spinner).
        show_alert: Show a modal alert instead of a toast.
    """
    try:
        _connector(platform).answer_callback_query(callback_query_id, text, show_alert=show_alert)
    except Exception:  # pragma: no cover - network errors must not break the callback
        logger.exception("Could not answer the panel callback query")


def _show(
    platform: str, *, chat_id: str, message_id: str, screen: _Screen, user_id: str = ""
) -> None:
    """Render one screen: edit in place when possible, else send a new message.

    Both branches keep the single-active-panel FSM in sync (a rendered panel
    is recorded so a later reply-key press or ``❌ بستن`` can remove it).

    Args:
        platform: Platform name.
        chat_id: Chat the pressed message belongs to.
        message_id: Id of the pressed message; numeric truthy values edit it.
        screen: The screen to render.
        user_id: Owner who triggered the render (recorded in the FSM row).
    """
    if not screen.text and not screen.buttons:
        return
    from apps.bridge.uistate import remember_render
    from apps.platforms.bale import build_inline_markup

    markup = build_inline_markup(screen.buttons)
    try:
        connector = _connector(platform)
        if str(message_id).strip().isdigit():
            connector.edit_message_text(chat_id, int(message_id), screen.text, markup)
            remember_render(platform, chat_id, message_id, markup, user_id=user_id)
        else:
            result = connector.send_inline_keyboard(chat_id, screen.text, screen.buttons)
            if isinstance(result, dict):
                remember_render(
                    platform, chat_id, result.get("message_id", ""), markup, user_id=user_id
                )
    except Exception:  # pragma: no cover - network errors are logged, never raised
        logger.exception("Could not render the admin panel screen on %s", platform)


def _reply(platform: str, chat_id: str, screen: _Screen) -> None:
    """Deliver a prompt answer through the platform's command handler.

    Used by :func:`consume_prompt` (a plain-text message arrived, so there is
    no message id to edit): the reply goes out through
    :func:`apps.bridge.commands.get_command_handler`, falling back to the raw
    connector when no handler is registered.

    Args:
        platform: Platform name.
        chat_id: Chat to answer in.
        screen: The screen (text + optional buttons) to deliver.
    """
    from apps.bridge.commands import get_command_handler

    try:
        handler = get_command_handler(platform)
        if handler is None:  # pragma: no cover - every live platform registers one
            connector = _connector(platform)
            if screen.buttons:
                connector.send_inline_keyboard(chat_id, screen.text, screen.buttons)
            else:
                connector.send_message(chat_id, screen.text)
            return
        if screen.buttons:
            from apps.platforms.bale import build_inline_markup

            handler.send_screen(chat_id, screen.text, markup=build_inline_markup(screen.buttons))
        else:
            handler.send_message(chat_id, screen.text)
    except Exception:  # pragma: no cover - a reply failure must not break the webhook
        logger.exception("Could not deliver the panel reply to %s", chat_id)


# --- sections ---------------------------------------------------------------


def _stats_screen() -> _Screen:
    """Build the 30-day financial report (revenue, ARPU, conversions).

    Returns:
        The stats screen with ``🔄 به‌روزرسانی`` and the back button.
    """
    from apps.analytics.services import AnalyticsService

    data = AnalyticsService.revenue(days=30)
    total = int(data.get("revenue_total") or 0)
    users = int(data.get("total_users") or 0)
    paying = int(data.get("paying_users") or 0)
    arpu = data.get("arpu")
    if arpu is None:  # a payload without ARPU computes it here
        arpu = round(total / users, 1) if users else 0
    conversions = round(paying / users * 100, 1) if users else 0.0
    topups = data.get("topups") or {}
    rate = topups.get("success_rate")
    rate_text = f"{round(float(rate) * 100, 1)}٪" if rate is not None else "—"
    lines = [
        "📊 آمار و گزارشات مالی (۳۰ روز اخیر)",
        "━━━━━━━━━━━━━━━━━",
        f"💰 درآمد کل: {total:,} ریال",
        f"⬆️ درآمد شارژ کیف پول: {int(data.get('revenue_topups') or 0):,} ریال",
        f"📦 درآمد خرید پلن: {int(data.get('revenue_plans') or 0):,} ریال",
        f"👤 درآمد هر کاربر (ARPU): {float(arpu):,.0f} ریال",
        f"👥 کاربران: {users} | پرداخت‌کنندگان: {paying} ({conversions}٪ تبدیل)",
        f"✅ نرخ موفقیت شارژ: {rate_text}",
    ]
    lines += _ai_token_lines()
    buttons = [[("🔄 به‌روزرسانی", f"{PANEL_PREFIX}stats")]]
    return _Screen(text="\n".join(lines), buttons=_with_back(buttons))


def _ai_token_lines() -> list[str]:
    """Build the live AI token block of the Stats section (flag ``AI_QUOTAS``).

    Returns:
        The Persian metric lines (today / month / top spenders), or ``[]``
        while the accounting flag is off.
    """
    from config.feature_flags import FEATURE_FLAGS

    if not FEATURE_FLAGS["AI_QUOTAS"]:
        return ["", "🤖 هوش مصنوعی: غیرفعال (FEATURE_AI_QUOTAS=false)"]
    from apps.ai import usage

    stats = usage.admin_stats()
    lines = [
        "",
        "🤖 مصرف توکن هوش مصنوعی (زنده)",
        "━━━━━━━━━━━━━━━━━",
        (
            f"📅 امروز: {stats['tokens_today']:,} توکن "
            f"(ورودی {stats['prompt_today']:,} / خروجی {stats['completion_today']:,})"
        ),
        f"🗓 این ماه: {stats['tokens_month']:,} توکن",
        (f"🔁 فراخوانی‌ها: {stats['calls_today']:,} امروز / " f"{stats['calls_month']:,} این ماه"),
        f"👥 کاربران فعال امروز: {stats['users_today']:,}",
    ]
    for rank, row in enumerate(stats["top_users"], start=1):
        lines.append(f"   {rank}. {row['user_id']} — {row['tokens']:,} توکن")
    return lines


def _gateway_screen(*, platform: str, user_id: str, note: str = "") -> _Screen:
    """Build the gateway + card-to-card screen.

    Args:
        platform: Platform name (kept for a uniform section signature).
        user_id: Owner pressing (unused here, uniform signature).
        note: Optional ``✅``/``❌`` line rendered above the body.

    Returns:
        The gateway screen with switch buttons and the back button.
    """
    from apps.core import system_config
    from apps.payments.models import CardInfo

    config = system_config.gateway_settings()
    gateway = str(config.get("gateway") or "").strip()
    active_card = CardInfo.active()
    if active_card is not None:
        card_line = f"روشن — {active_card.card_number}"
    elif CardInfo.objects.exists():
        card_line = "خاموش — کارت غیرفعال"
    else:
        card_line = "خاموش — کارتی ثبت نشده"
    lines = [
        "💳 مدیریت درگاه‌ها و کارت‌ها",
        "━━━━━━━━━━━━━━━━━",
        f"درگاه فعال: {GATEWAY_LABELS.get(gateway, gateway)}",
        f"حالت تست (Sandbox): {'روشن' if config.get('sandbox') else 'خاموش'}",
        f"کارت به کارت: {card_line}",
    ]
    buttons = [
        [
            ("زرین‌پال", f"{PANEL_PREFIX}gw:zarinpal"),
            ("آیدی‌پی", f"{PANEL_PREFIX}gw:idpay"),
        ],
        [("🔕 قطع درگاه", f"{PANEL_PREFIX}gw:none")],
        [
            (
                f"💳 کارت به کارت: {'روشن' if active_card else 'خاموش'}",
                f"{PANEL_PREFIX}gw:card",
            )
        ],
    ]
    return _Screen(text=_with_notice("\n".join(lines), note), buttons=_with_back(buttons))


def _toggle_card(*, platform: str, user_id: str) -> _Screen:
    """Flip the card-to-card switch through the existing card service.

    Args:
        platform: Platform name.
        user_id: Owner pressing (recorded as ``updated_by``).

    Returns:
        The re-rendered gateway screen with a ``✅`` line, or an alert when
        no card is registered at all.
    """
    from apps.adminpanel.restrictions import audit
    from apps.payments import card as card_module
    from apps.payments.models import CardInfo

    target = CardInfo.active() or CardInfo.objects.order_by("-updated_at").first()
    if target is None:
        return _Screen(alert="کارتی ثبت نشده است؛ ابتدا کارت را از پنل وب اضافه کنید.")
    try:
        updated = card_module.update_card(
            card_id=target.pk, fields={"is_active": not target.is_active}, updated_by=user_id
        )
    except card_module.CardPaymentError as exc:
        return _gateway_screen(platform=platform, user_id=user_id, note=f"❌ {exc}")
    audit(
        notify=True,
        admin_id=user_id,
        platform=platform,
        action="card_update",
        target_id=str(updated.pk),
        reason=AUDIT_REASON,
        detail={"is_active": bool(updated.is_active)},
    )
    note = "✅ کارت به کارت روشن شد." if updated.is_active else "✅ کارت به کارت خاموش شد."
    return _gateway_screen(platform=platform, user_id=user_id, note=note)


def _gateway_action(value: str, *, platform: str, user_id: str) -> _Screen:
    """Switch the active gateway (or the card switch) and audit the change.

    Args:
        value: ``zarinpal`` / ``idpay`` / ``none`` / ``card``.
        platform: Platform name.
        user_id: Owner pressing (recorded as ``updated_by``).

    Returns:
        The re-rendered gateway screen with a ``✅``/``❌`` line, or an alert
        for an unknown value.
    """
    from apps.adminpanel.restrictions import audit
    from apps.core import system_config
    from apps.core.system_config import ConfigError

    if value == "card":
        return _toggle_card(platform=platform, user_id=user_id)
    if value not in ("zarinpal", "idpay", "none"):
        return _Screen(alert=INVALID_SECTION)
    new_gateway = "" if value == "none" else value
    try:
        system_config.set_gateway({"gateway": new_gateway}, updated_by=user_id)
    except ConfigError as exc:
        return _gateway_screen(platform=platform, user_id=user_id, note=f"❌ {exc}")
    audit(
        notify=True,
        admin_id=user_id,
        platform=platform,
        action="gateway_cfg",
        target_id="payment_gateway",
        reason=AUDIT_REASON,
        detail={"gateway": new_gateway},
    )
    if value == "none":
        note = "✅ درگاه پرداخت قطع شد (فقط کارت به کارت)."
    else:
        note = f"✅ درگاه پرداخت روی «{GATEWAY_LABELS.get(new_gateway, new_gateway)}» تنظیم شد."
    return _gateway_screen(platform=platform, user_id=user_id, note=note)


def _ai_badge(row: dict) -> str:
    """Return the status badge of one serialized key row.

    Args:
        row: Payload from :func:`apps.ai.services.key_rows`.

    Returns:
        ``فعال ✅`` / ``غیرفعال ❌`` / ``مهلت 429 ⏳``.
    """
    if not row.get("active"):
        return "غیرفعال ❌"
    raw = str(row.get("rate_limited_until") or "")
    if raw:
        try:
            if datetime.fromisoformat(raw) > timezone.now():
                return "مهلت 429 ⏳"
        except ValueError:  # pragma: no cover - the service writes ISO strings
            logger.debug("Unparseable rate_limited_until %r", raw)
    return "فعال ✅"


def _ai_screen(*, platform: str, note: str = "") -> _Screen:
    """Build the AI key list (masked values only — never the raw secret).

    Args:
        platform: Platform name (unused here, uniform signature).
        note: Optional ``✅``/``❌`` line rendered above the body.

    Returns:
        The key screen with per-key toggle/delete buttons, ``➕ افزودن کلید``
        and the back button.
    """
    from apps.ai.services import key_rows

    rows = key_rows()
    lines = ["🤖 مدیریت کلیدهای AI", "━━━━━━━━━━━━━━━━━"]
    buttons: list[list[tuple[str, str]]] = []
    if not rows:
        lines.append("هنوز کلیدی ثبت نشده است؛ با دکمه «➕ افزودن کلید AI» شروع کنید.")
    for row in rows:
        model = str(row.get("model") or "پیش‌فرض")
        lines.append(
            f"• {row.get('label') or '—'} — {row.get('masked')}\n"
            f"  سرویس: {row.get('provider')} | مدل: {model} | وضعیت: {_ai_badge(row)}"
        )
        active = bool(row.get("active"))
        key_id = row.get("id")
        buttons.append(
            [
                (
                    "🔐 غیرفعال‌سازی" if active else "🔐 فعال‌سازی",
                    f"{PANEL_PREFIX}ai:tgl:{key_id}",
                ),
                ("🗑 حذف", f"{PANEL_PREFIX}ai:del:{key_id}"),
            ]
        )
    buttons.append([("➕ افزودن کلید AI", f"{PANEL_PREFIX}ai:add")])
    return _Screen(text=_with_notice("\n".join(lines), note), buttons=_with_back(buttons))


def _ai_action(action: str, raw_id: str, *, platform: str, user_id: str) -> _Screen:
    """Toggle or delete one AI key and audit the change.

    Args:
        action: ``tgl`` or ``del``.
        raw_id: Raw key id from the callback data.
        platform: Platform name.
        user_id: Owner pressing (the audit actor).

    Returns:
        The re-rendered key list with a ``✅``/``❌`` line.
    """
    from apps.adminpanel.restrictions import audit
    from apps.ai.services import AIKeyError, mutate_key

    try:
        key_id = int(raw_id)
    except (TypeError, ValueError):
        return _ai_screen(platform=platform, note="❌ شناسه کلید نامعتبر است.")
    try:
        key = mutate_key(key_id, "toggle" if action == "tgl" else "delete")
    except AIKeyError as exc:
        return _ai_screen(platform=platform, note=f"❌ {exc}")
    audit(
        notify=True,
        admin_id=user_id,
        platform=platform,
        action="ai_key_toggle" if action == "tgl" else "ai_key_delete",
        target_id=str(key_id),
        reason=AUDIT_REASON,
        detail={"masked": key.masked, "active": bool(key.active)},
    )
    if action == "tgl":
        state = "فعال شد" if key.active else "غیرفعال شد"
        note = f"✅ کلید {key.masked} {state}."
    else:
        note = f"✅ کلید {key.masked} حذف شد."
    return _ai_screen(platform=platform, note=note)


def _ai_route(rest: str, *, platform: str, user_id: str) -> _Screen:
    """Route the part of an ``adm:ai:…`` token after ``ai:``.

    Args:
        rest: ``add`` / ``tgl:<id>`` / ``del:<id>``.
        platform: Platform name.
        user_id: Owner pressing.

    Returns:
        The target screen (or the invalid-section alert).
    """
    if rest == "add":
        arm_prompt(platform=platform, user_id=user_id, state=PROMPT_AI_KEY)
        return _ai_screen(platform=platform, note=f"📨 {ADD_KEY_PROMPT}")
    parts = rest.split(":", 1)
    if len(parts) == 2 and parts[0] in ("tgl", "del"):
        return _ai_action(parts[0], parts[1], platform=platform, user_id=user_id)
    return _Screen(alert=INVALID_SECTION)


def _crm_home() -> _Screen:
    """Build the CRM landing screen (search is the only entry point).

    Returns:
        The CRM screen with ``🔍 جستجوی کاربر`` and the back button.
    """
    lines = [
        "👥 مدیریت کاربران و CRM",
        "━━━━━━━━━━━━━━━━━",
        "آیدی عددی کاربر را جستجو کنید تا کارت او باز شود؛",
        "موجودی، اشتراک و عملیات پولی همه از همان کارت انجام می‌شود.",
    ]
    buttons = [[("🔍 جستجوی کاربر", f"{PANEL_PREFIX}crm:find")]]
    return _Screen(text="\n".join(lines), buttons=_with_back(buttons))


def _find_prompt_screen() -> _Screen:
    """Build the screen that arms the CRM id prompt.

    Returns:
        The instruction screen (back button only besides the text).
    """
    lines = [
        "🔍 جستجوی کاربر",
        "━━━━━━━━━━━━━━━━━",
        CRM_FIND_PROMPT,
    ]
    return _Screen(text="\n".join(lines), buttons=_with_back([]))


def _user_card(*, uid: str, platform: str, note: str = "") -> _Screen:
    """Build the CRM card of one user (id, name, wallet, role and plan).

    Args:
        uid: User id to look up.
        platform: Platform name.
        note: Optional ``✅``/``❌`` line rendered above the body.

    Returns:
        The card with charge/deposit/gift buttons and the back button; an
        unknown id yields a clean Persian error screen (never an exception).
    """
    from . import crm

    try:
        payload: dict | None = crm.user_profile(query=str(uid), platform=platform)
    except crm.CrmError as exc:
        payload = None
        note = note or f"❌ {exc}"
    if payload is None:
        return _Screen(text=note or f"❌ کاربری با شناسه {uid} پیدا نشد.", buttons=_with_back([]))
    username = str(payload.get("username") or "")
    subscription = payload.get("subscription")
    if subscription:
        plan_title = str(subscription.get("plan") or "—")
        plan_state = "فعال" if subscription.get("is_valid") else "غیرفعال"
        sub_line = f"{plan_title} ({plan_state})"
    else:
        sub_line = "—"
    lines = [
        f"👤 کاربر {payload.get('user_id')}",
        "━━━━━━━━━━━━━━━━━",
        f"نام: {payload.get('name') or '—'}",
        f"نام کاربری: @{username if username else '—'}",
        f"موجودی: {int(payload.get('balance') or 0):,} ریال",
        f"نقش: {payload.get('role') or '—'}",
        f"اشتراک: {sub_line}",
    ]
    buttons = [
        [
            ("+۵۰٬۰۰۰ شارژ", f"{PANEL_PREFIX}crm:bal:{uid}"),
            ("−۵۰٬۰۰۰ شارژ", f"{PANEL_PREFIX}crm:dep:{uid}"),
        ],
        [("🎁 هدیه ۷ روز اشتراک", f"{PANEL_PREFIX}crm:gift:{uid}")],
    ]
    return _Screen(text=_with_notice("\n".join(lines), note), buttons=_with_back(buttons))


def _crm_action(action: str, uid: str, *, platform: str, user_id: str) -> _Screen:
    """Apply one CRM money action (charge, deposit or gift) and audit it.

    Args:
        action: ``bal`` (+50,000), ``dep`` (−50,000) or ``gift`` (7 days).
        uid: Target user id.
        platform: Platform name.
        user_id: Owner pressing (the audit actor).

    Returns:
        The re-rendered user card with a ``✅``/``❌`` line.
    """
    from apps.adminpanel.restrictions import audit

    from . import crm

    if crm.resolve(str(uid), platform=platform) is None:
        return _Screen(text=f"❌ کاربری با شناسه {uid} پیدا نشد.", buttons=_with_back([]))

    if action == "gift":
        from apps.subscriptions.services import SubscriptionError, SubscriptionService

        try:
            SubscriptionService.grant_free(user_id=str(uid), platform=platform, days=7)
        except SubscriptionError as exc:
            return _user_card(uid=uid, platform=platform, note=f"❌ {exc}")
        audit(
            notify=True,
            admin_id=user_id,
            platform=platform,
            action="gift_plan",
            target_id=str(uid),
            reason=AUDIT_REASON,
            detail={"days": 7},
        )
        return _user_card(uid=uid, platform=platform, note="✅ هدیه ۷ روز اشتراک فعال شد.")

    from apps.wallet.services import WalletError, WalletService

    amount = 50000 if action == "bal" else -50000
    description = (
        "شارژ دستی از پنل اینلاین /admin" if amount > 0 else "کسر دستی از پنل اینلاین /admin"
    )
    try:
        txn = WalletService.adjust(
            user_id=str(uid),
            amount=amount,
            platform=platform,
            description=description,
            performed_by=user_id,
        )
    except WalletError as exc:
        return _user_card(uid=uid, platform=platform, note=f"❌ {exc}")
    audit(
        notify=True,
        admin_id=user_id,
        platform=platform,
        action="balance_adj",
        target_id=str(uid),
        reason=AUDIT_REASON,
        detail={"amount": amount, "balance_after": txn.balance_after},
    )
    note = "✅ ۵۰٬۰۰۰ ریال شارژ شد." if amount > 0 else "✅ ۵۰٬۰۰۰ ریال کسر شد."
    return _user_card(uid=uid, platform=platform, note=note)


def _crm_route(rest: str, *, platform: str, user_id: str) -> _Screen:
    """Route the part of an ``adm:crm:…`` token after ``crm:``.

    Args:
        rest: ``find`` / ``bal:<uid>`` / ``dep:<uid>`` / ``gift:<uid>``.
        platform: Platform name.
        user_id: Owner pressing.

    Returns:
        The target screen (or the invalid-section alert).
    """
    if rest == "find":
        arm_prompt(platform=platform, user_id=user_id, state=PROMPT_CRM_USER)
        return _find_prompt_screen()
    parts = rest.split(":", 1)
    if len(parts) == 2 and parts[0] in ("bal", "dep", "gift"):
        return _crm_action(parts[0], parts[1], platform=platform, user_id=user_id)
    return _Screen(alert=INVALID_SECTION)


# --- admin management (owner only) ------------------------------------------


def _admin_identity(platform: str, user_id: str):
    """Resolve the owner's identity for the admin-management screens."""
    from .auth import AdminAuth

    return AdminAuth.resolve(user_id=str(user_id), platform=platform)


def _admins_home(*, platform: str, user_id: str, note: str = "") -> _Screen:
    """The admin-management home: the roster and the ``add`` button."""
    from .auth import AdminAuth
    from .domain import AdminService

    identity = AdminAuth.resolve(user_id=str(user_id), platform=platform)
    rows = AdminService.list_admins(actor=identity)
    lines = ["🛡 <b>مدیریت ادمین‌ها</b>", "━━━━━━━━━━━━━━━━━"]
    buttons: list[list[tuple[str, str]]] = []
    for row in rows:
        perms = (
            "دسترسی کامل" if row["is_main"] else (", ".join(row["permissions"]) or "بدون دسترسی")
        )
        mark = "👑" if row["is_main"] else "🛡"
        title = f"{mark} {row['name'] or row['user_id']}"
        lines.append(f"• <code>{row['user_id']}</code> — {perms}")
        buttons.append([(title, f"{PANEL_PREFIX}admins:{row['user_id']}")])
    lines += [
        "",
        "برای افزودن، شناسه عددی کاربر را در پاسخ بفرستید.",
        "دسترسی‌های هر مدیر از صفحهٔ خودش روشن/خاموش می‌شود.",
    ]
    if note:
        lines.append(f"\n{note}")
    buttons.append([("➕ افزودن مدیر", f"{PANEL_PREFIX}admins:add")])
    return _Screen(text="\n".join(lines), buttons=_with_back(buttons))


def _admin_detail(user_id_admin: str, *, platform: str, user_id: str) -> _Screen:
    """One admin: role, and every capability as a toggle button."""
    from .auth import ADMIN_PERMISSIONS, AdminAuth
    from .domain import AdminError, AdminService

    identity = AdminAuth.resolve(user_id=str(user_id), platform=platform)
    try:
        rows = AdminService.list_admins(actor=identity)
    except Exception as exc:  # pragma: no cover - owner-gated panel
        return _Screen(text=f"❌ {exc}", buttons=_with_back([]))
    uid = str(user_id_admin)
    row = next((r for r in rows if r["user_id"] == uid), None)
    if row is None:
        return _Screen(text=f"❌ مدیر «{uid}» پیدا نشد.", buttons=_with_back([]))

    granted = set(row["permissions"])
    lines = [
        "🛡 <b>دسترسی‌های مدیر</b>",
        "━━━━━━━━━━━━━━━━━",
        f"🆔 <code>{row['user_id']}</code>",
        f"👤 نام: {row['name'] or '—'}",
        f"🔗 یوزرنیم: @{row['username'] or '—'}",
        f"🎖 نقش: {row['role']}",
        (
            "دسترسی کامل (مدیر اصلی)"
            if row["is_main"]
            else ("فعال: " + (", ".join(row["permissions"]) or "—"))
        ),
        "",
        "دکمه‌ها را برای روشن/خاموش کردن هر دسترسی بزنید:",
    ]
    buttons = [
        [
            (
                f"{'✅' if key in granted else '⬜'} {label}",
                f"{PANEL_PREFIX}admins:perm:{uid}:{key}",
            )
        ]
        for key, (label, _description) in ADMIN_PERMISSIONS.items()
    ]
    if not row["is_main"]:
        buttons.append([("🗑 حذف از مدیران", f"{PANEL_PREFIX}admins:rm:{uid}")])
    return _Screen(text="\n".join(lines), buttons=_with_back(buttons))


def _admins_route(rest: str, *, platform: str, user_id: str) -> _Screen:
    """Map the part after ``adm:admins`` to its screen."""
    from .domain import AdminError, AdminService

    identity = _admin_identity(platform, user_id)
    if not rest:
        return _admins_home(platform=platform, user_id=user_id)
    if rest == "add":
        arm_prompt(platform=platform, user_id=user_id, state=PROMPT_ADMIN_ADD)
        return _admins_home(
            platform=platform, user_id=user_id, note="✏️ شناسه عددی کاربر را بفرستید:"
        )
    try:
        if rest.startswith("perm:"):
            _, uid, key = rest.split(":", 2)
            row = next(
                (r for r in AdminService.list_admins(actor=identity) if r["user_id"] == uid),
                None,
            )
            if row is None:
                return _Screen(text=f"❌ مدیر «{uid}» پیدا نشد.", buttons=_with_back([]))
            granted = set(row["permissions"]) ^ {key}
            AdminService.set_admin_permissions(
                actor=identity,
                user_id=uid,
                permissions=sorted(granted),
                reason=f"تغییر دسترسی {key}",
            )
            return _admin_detail(uid, platform=platform, user_id=user_id)
        if rest.startswith("rm:"):
            AdminService.remove_admin(actor=identity, user_id=rest[3:], reason="حذف مدیر از پنل")
            return _admins_home(platform=platform, user_id=user_id, note="✅ مدیر حذف شد.")
        return _admin_detail(rest, platform=platform, user_id=user_id)
    except AdminError as exc:
        return _Screen(text=f"❌ {exc}", buttons=_with_back([]))


def _consume_admin_add(*, platform: str, chat_id: str, user_id: str, value: str) -> None:
    """Add an admin from the id the owner typed after ``➕ افزودن مدیر``."""
    from .domain import AdminError, AdminService

    parts = value.split()
    raw = parts[0] if parts else ""
    if not raw.isdigit():
        arm_prompt(platform=platform, user_id=user_id, state=PROMPT_ADMIN_ADD)
        _reply(
            platform,
            chat_id,
            _admins_home(platform=platform, user_id=user_id, note="❌ شناسه باید عددی باشد."),
        )
        return
    identity = _admin_identity(platform, user_id)
    permissions = parts[1] if len(parts) > 1 else ""
    try:
        row = AdminService.add_admin(
            actor=identity, user_id=raw, permissions=permissions, reason="افزودن مدیر از پنل"
        )
    except AdminError as exc:
        arm_prompt(platform=platform, user_id=user_id, state=PROMPT_ADMIN_ADD)
        _reply(
            platform, chat_id, _admins_home(platform=platform, user_id=user_id, note=f"❌ {exc}")
        )
        return
    _reply(
        platform,
        chat_id,
        _admins_home(
            platform=platform,
            user_id=user_id,
            note=(
                f"✅ مدیر {row['user_id']} اضافه شد — "
                f"دسترسی‌ها: {', '.join(row['permissions']) or 'بدون دسترسی'}"
            ),
        ),
    )


def _health_screen() -> _Screen:
    """Build the system-error health screen.

    Returns:
        ``format_health_report()`` (exact ``STABLE_TEXT`` when empty) with
        clean/refresh buttons and the back button.
    """
    from apps.core.errors import format_health_report

    buttons = [
        [("🧹 پاک‌سازی لاگ‌ها", f"{PANEL_PREFIX}health:clean")],
        [("🔄 به‌روزرسانی", f"{PANEL_PREFIX}health")],
    ]
    return _Screen(text=format_health_report(), buttons=_with_back(buttons))


def _health_clean(*, platform: str, user_id: str) -> _Screen:
    """Delete every system-error row and audit the cleanup.

    Args:
        platform: Platform name.
        user_id: Owner pressing (the audit actor).

    Returns:
        The health screen (now showing the stable text) answered with the
        ``✅ لاگ‌ها پاک شد`` toast.
    """
    from apps.adminpanel.restrictions import audit
    from apps.core.models import SystemErrorLog

    SystemErrorLog.objects.all().delete()
    audit(
        admin_id=user_id,
        platform=platform,
        action="health_clean",
        target_id="system_error_log",
        reason="پاک‌سازی از پنل اینلاین /admin",
    )
    screen = _health_screen()
    screen.toast = HEALTH_CLEAN_TOAST
    return screen


def _logs_screen(*, platform: str, user_id: str, note: str = "") -> _Screen:
    """Build the log-channel configuration screen.

    Args:
        platform: Platform name (unused here, uniform signature).
        user_id: Owner pressing (unused here, uniform signature).
        note: Optional ``✅``/``❌`` line rendered above the body.

    Returns:
        The channel screen with toggle/set buttons and the back button.
    """
    from apps.logs import channel

    current = channel.settings()
    enabled = bool(current.get("enabled"))
    channel_id = str(current.get("channel_id") or "")
    lines = [
        "📢 تنظیمات کانال لاگ",
        "━━━━━━━━━━━━━━━━━",
        f"شناسه کانال: {channel_id or '—'}",
        f"وضعیت ارسال: {'🟢 روشن' if enabled else '🔴 خاموش'}",
        "",
        "💡 یک پیام را از کانال به ربات فوروارد کنید تا شناسه خودکار ثبت و روشن شود.",
    ]
    buttons = [
        [("🟢 روشن" if not enabled else "🔴 خاموش", f"{PANEL_PREFIX}logs:toggle")],
        [("✏️ تغییر شناسه کانال", f"{PANEL_PREFIX}logs:set")],
    ]
    return _Screen(text=_with_notice("\n".join(lines), note), buttons=_with_back(buttons))


def _logs_toggle(*, platform: str, user_id: str) -> _Screen:
    """Flip the log-channel switch and audit the change.

    Args:
        platform: Platform name.
        user_id: Owner pressing (recorded as ``updated_by``).

    Returns:
        The re-rendered channel screen with a ``✅`` line.
    """
    from apps.adminpanel.restrictions import audit
    from apps.logs import channel

    current = channel.settings()
    new_state = not bool(current.get("enabled"))
    merged = channel.set_settings({"enabled": new_state}, updated_by=user_id)
    audit(
        notify=True,
        admin_id=user_id,
        platform=platform,
        action="logs_cfg",
        target_id="log_channel",
        reason=AUDIT_REASON,
        detail={"enabled": bool(merged.get("enabled"))},
    )
    note = "✅ کانال لاگ روشن شد." if new_state else "✅ کانال لاگ خاموش شد."
    return _logs_screen(platform=platform, user_id=user_id, note=note)


def _logs_set_prompt(*, platform: str, user_id: str) -> _Screen:
    """Arm the channel-id prompt and show the format hint.

    Args:
        platform: Platform name.
        user_id: Owner pressing.

    Returns:
        The instruction screen (back button only besides the text).
    """
    arm_prompt(platform=platform, user_id=user_id, state=PROMPT_LOG_CHANNEL)
    lines = ["✏️ تغییر شناسه کانال", "━━━━━━━━━━━━━━━━━", LOG_SET_PROMPT]
    return _Screen(text="\n".join(lines), buttons=_with_back([]))


def _bot_toggle(*, platform: str, user_id: str) -> _Screen:
    """Flip the global ``BOT_ENABLED`` kill switch (owner only).

    Args:
        platform: Platform making the change.
        user_id: Owner id (audit actor).

    Returns:
        The refreshed panel home so the owner sees the new state at once.
    """
    from apps.core import bot_settings

    enabled = not bot_settings.bot_enabled()
    bot_settings.set_maintenance(enabled=not enabled, updated_by=user_id)
    toast = "✅ ربات فعال شد." if enabled else "🔴 ربات خاموش شد (کاربران پیام نگه‌داری می‌بینند)."
    return _Screen(
        text=panel_text(),
        buttons=panel_menu_buttons(user_id=user_id, platform=platform),
        toast=toast,
    )


def _service_toggle(key: str, *, platform: str, user_id: str) -> _Screen:
    """Flip one per-service visibility switch (owner only).

    A service that is switched off is hidden from the user keyboards entirely
    (strict visibility) rather than being shown as a button that refuses.

    Args:
        key: The switch name (``AI_ENABLED`` / ``FILE_TOOLS_ENABLED`` /
            ``PAYMENTS_ENABLED``).
        platform: Platform making the change.
        user_id: Owner id (audit actor).

    Returns:
        The refreshed panel home, or an alert for an unknown key.
    """
    from apps.core import bot_settings

    if key not in bot_settings.DEFAULTS:
        return _Screen(alert=INVALID_SECTION)
    was_on = bot_settings.service_on(key)
    now_on = bot_settings.set_service(key, enabled=not was_on, updated_by=user_id)
    state = "فعال ✅" if now_on else "غیرفعال ❌"
    return _Screen(
        text=panel_text(),
        buttons=panel_menu_buttons(user_id=user_id, platform=platform),
        toast=f"{key} → {state}",
    )


def _routing_toggle(*, platform: str, user_id: str) -> _Screen:
    """Flip targeted support routing (owner only).

    Off (the default) sends every ticket to the system owner; on lets the user
    choose between the owner and a specific admin.

    Args:
        platform: Platform making the change.
        user_id: Owner id (audit actor).

    Returns:
        The refreshed panel home.
    """
    from apps.support.commands import routing_enabled, set_routing

    now_on = set_routing(enabled=not routing_enabled(), updated_by=user_id)
    _audit(
        user_id=user_id,
        platform=platform,
        action="support_routing",
        detail={"enabled": now_on},
    )
    return _Screen(
        text=panel_text(),
        buttons=panel_menu_buttons(user_id=user_id, platform=platform),
        toast=f"مسیریابی تیکت: {'فعال ✅' if now_on else 'غیرفعال ❌'}",
    )


def _join_toggle(*, platform: str, user_id: str) -> _Screen:
    """Flip the mandatory-channel gate (owner only).

    Args:
        platform: Platform making the change.
        user_id: Owner id (audit actor).

    Returns:
        The refreshed panel home, or an alert when no channel is configured
        (a gate without a channel would lock every user out).
    """
    from apps.bridge import join_gate
    from apps.core import bot_settings

    channels = join_gate.required_channels()
    if not channels:
        return _Screen(alert="ابتدا کانال رسمی را تنظیم کنید (✏️ تنظیم کانال رسمی).")

    was_on = bot_settings.is_on(bot_settings.MANDATORY_CHANNEL_KEY)
    bot_settings.set_value(
        bot_settings.MANDATORY_CHANNEL_KEY,
        "off" if was_on else "on",
        updated_by=user_id,
    )
    _audit(
        user_id=user_id,
        platform=platform,
        action="mandatory_channel",
        detail={"enabled": not was_on, "channels": channels},
    )
    return _Screen(
        text=panel_text(),
        buttons=panel_menu_buttons(user_id=user_id, platform=platform),
        toast=f"عضویت اجباری: {'فعال ✅' if not was_on else 'غیرفعال ❌'}",
    )


def _join_set_prompt(*, platform: str, user_id: str) -> _Screen:
    """Ask the owner for the official channel username/id.

    Args:
        platform: Platform making the change.
        user_id: Owner id (who will type the next message).

    Returns:
        A screen asking for the channel reference.
    """
    from apps.core import bot_settings

    arm_prompt(platform=platform, user_id=user_id, state=PROMPT_JOIN_CHANNEL)
    current = bot_settings.get(bot_settings.CHANNEL_KEY) or "—"
    lines = [
        "✏️ تنظیم کانال رسمی",
        "━━━━━━━━━━━━━━━━━",
        f"کانال فعلی: {current}",
        "",
        "نام کاربری یا شناسه کانال را بفرستید (مثال: @mychannel یا -1001234567890).",
        "برای غیرفعال کردن، کلمه «off» را بفرستید.",
    ]
    return _Screen(text="\n".join(lines), buttons=_with_back([]))


def _audit(
    *,
    user_id: str,
    platform: str,
    action: str,
    detail: dict | None = None,
    reason: str = "",
) -> None:
    """Record one owner action in the admin audit log (best effort).

    Args:
        user_id: Owner id.
        platform: Platform the action came from.
        action: Machine name of the action.
        detail: Extra JSON-serialisable facts.
        reason: Human-readable reason stored with the audit row.
    """
    try:
        from apps.adminpanel.restrictions import audit as audit_row

        audit_row(
            notify=True,
            admin_id=str(user_id),
            platform=platform,
            action=action[:20],
            target_id="-",
            reason=reason or "تنظیم سوییچ پنل",
            detail=detail or {},
        )
    except Exception:  # pragma: no cover - auditing must never break a toggle
        logger.debug("Could not record the admin audit row", exc_info=True)


def _route(token: str, *, platform: str, user_id: str) -> _Screen:
    """Map one ``adm:`` token to the screen it must render.

    Section flags are checked here, before any section work: a section whose
    flag is off answers with a modal alert and renders nothing.

    Args:
        token: Callback part after ``adm:`` (``stats``, ``gw:zarinpal`` …).
        platform: Platform name.
        user_id: Owner pressing (audit actor / ``updated_by``).

    Returns:
        The screen to render — ``_Screen.alert`` set means "answer only".
    """
    if token in ("", "home"):
        return _Screen(
            text=panel_text(), buttons=panel_menu_buttons(user_id=user_id, platform=platform)
        )
    if token == "stats":
        return _stats_screen()
    if token == "bot:toggle":
        return _bot_toggle(platform=platform, user_id=user_id)
    if token.startswith("svc:"):
        return _service_toggle(token.split(":", 1)[1], platform=platform, user_id=user_id)
    if token == "sup:routing":
        return _routing_toggle(platform=platform, user_id=user_id)
    if token == "join:toggle":
        return _join_toggle(platform=platform, user_id=user_id)
    if token == "join:set":
        return _join_set_prompt(platform=platform, user_id=user_id)

    if token == "admins" or token.startswith("admins:"):
        return _admins_route(token[len("admins") :].lstrip(":"), platform=platform, user_id=user_id)

    head = token.split(":", 1)[0]
    # The gateway switches are ``adm:gw:<value>`` (short, per-button data).
    if head == "gw":
        head = "gateway"
    flag = SECTION_FLAGS.get(head)
    if flag is not None and not FEATURE_FLAGS[flag]:
        return _Screen(alert=SECTION_DISABLED)

    if head == "gateway":
        if token == "gateway":
            return _gateway_screen(platform=platform, user_id=user_id)
        return _gateway_action(token.split(":", 1)[1], platform=platform, user_id=user_id)
    if head == "ai":
        if token == "ai":
            return _ai_screen(platform=platform)
        return _ai_route(token.split(":", 1)[1], platform=platform, user_id=user_id)
    if head == "crm":
        if token == "crm":
            return _crm_home()
        return _crm_route(token.split(":", 1)[1], platform=platform, user_id=user_id)
    if head == "health":
        if token == "health":
            return _health_screen()
        if token == "health:clean":
            return _health_clean(platform=platform, user_id=user_id)
        return _Screen(alert=INVALID_SECTION)
    if head == "logs":
        if token == "logs":
            return _logs_screen(platform=platform, user_id=user_id)
        if token == "logs:toggle":
            return _logs_toggle(platform=platform, user_id=user_id)
        if token == "logs:set":
            return _logs_set_prompt(platform=platform, user_id=user_id)
        return _Screen(alert=INVALID_SECTION)
    return _Screen(alert=INVALID_SECTION)


# --- the single callback handler -------------------------------------------


def handle_panel_callback(
    *,
    platform: str,
    callback_data: str,
    callback_query_id: str,
    user_id: str,
    chat_id: str,
    message_id: str = "",
) -> None:
    """Route one ``adm:`` press (owner only) and render the target screen.

    The RBAC check runs here, at the top, before any routing: a non-owner is
    answered with :data:`apps.adminpanel.rbac.DENIED` as a modal alert and
    **nothing else happens** — no edit, no send, no audit. The press is then
    acknowledged so the client spinner clears even while the screen renders.

    Args:
        platform: Platform the press arrived on.
        callback_data: Raw ``callback_data`` (``adm:<token>``).
        callback_query_id: Press id used to answer the spinner/alert.
        user_id: Id of the user who pressed the button.
        chat_id: Chat the pressed message belongs to.
        message_id: Id of the pressed message; numeric values edit in place.
    """
    user_id = str(user_id)
    if not is_main_admin(user_id, platform):
        _answer(platform, callback_query_id, DENIED, show_alert=True)
        return
    # Clear the client spinner before any screen work happens.
    _answer(platform, callback_query_id, "")

    token = callback_data[len(PANEL_PREFIX) :] if callback_data.startswith(PANEL_PREFIX) else ""
    if token == "close":
        # Universal close: the spinner is cleared, now delete the panel and
        # forget the FSM row that pointed at it (zero-clutter rule B).
        from apps.bridge.uistate import close_panel

        close_panel(platform, chat_id, message_id, user_id=user_id)
        return
    screen = _route(token, platform=platform, user_id=user_id)
    if screen.alert:
        _answer(platform, callback_query_id, screen.alert, show_alert=True)
        return
    if screen.toast:
        _answer(platform, callback_query_id, screen.toast)
    _show(platform, chat_id=chat_id, message_id=message_id, screen=screen, user_id=user_id)


# --- pending prompt store ---------------------------------------------------


def _prompt_key(platform: str, user_id: str) -> str:
    """Return the ``_PENDING`` key for one user on one platform.

    Args:
        platform: Platform name.
        user_id: User id.

    Returns:
        The ``platform:user`` key.
    """
    return f"{platform}:{user_id}"


def arm_prompt(*, platform: str, user_id: str, state: str) -> None:
    """Arm one pending prompt for the next plain-text message of a user.

    Args:
        platform: Platform name.
        user_id: User allowed to answer (the owner).
        state: One of :data:`PROMPT_AI_KEY` / :data:`PROMPT_CRM_USER` /
            :data:`PROMPT_LOG_CHANNEL`.
    """
    _PENDING[_prompt_key(platform, user_id)] = state


def _consume_ai_key(*, platform: str, chat_id: str, user_id: str, value: str) -> None:
    """Store the AI key the owner just typed and re-render the key list.

    Args:
        platform: Platform name.
        chat_id: Chat to answer in.
        user_id: Owner answering (the audit actor).
        value: The raw key text — never echoed back (only ``masked``).
    """
    from apps.adminpanel.restrictions import audit
    from apps.ai.services import AIKeyError, create_key

    try:
        key = create_key(label="پنل تلگرام", api_key=value)
    except AIKeyError as exc:
        _reply(platform, chat_id, _ai_screen(platform=platform, note=f"❌ {exc}"))
        return
    audit(
        notify=True,
        admin_id=user_id,
        platform=platform,
        action="ai_key_add",
        target_id=str(key.pk),
        reason=AUDIT_REASON,
        detail={"masked": key.masked, "provider": key.provider},
    )
    _reply(platform, chat_id, _ai_screen(platform=platform, note=f"✅ کلید ذخیره شد: {key.masked}"))


def _consume_join_channel(*, platform: str, chat_id: str, user_id: str, value: str) -> None:
    """Store the official channel the owner typed and re-render the panel.

    Args:
        platform: Platform name.
        chat_id: Chat to answer in.
        user_id: Owner answering (recorded as ``updated_by``).
        value: Raw channel reference (``@handle``, ``-100…`` or ``off``).
    """
    from apps.adminpanel.restrictions import audit
    from apps.core import bot_settings

    raw = (value or "").strip()
    if raw.lower() in {"off", "none", "-", "خاموش"}:
        bot_settings.set_value(bot_settings.CHANNEL_KEY, "", updated_by=user_id)
        audit(
            notify=True,
            admin_id=user_id,
            platform=platform,
            action="join_channel",
            target_id="-",
            reason="کانال رسمی پاک شد",
        )
        _reply(
            platform,
            chat_id,
            _Screen(
                text="✅ عضویت اجباری کانال غیرفعال شد.",
                buttons=_with_back(panel_menu_buttons(user_id=user_id, platform=platform)),
            ),
        )
        return

    bot_settings.set_value(bot_settings.CHANNEL_KEY, raw, updated_by=user_id)
    audit(
        notify=True,
        admin_id=user_id,
        platform=platform,
        action="join_channel",
        target_id="-",
        reason=f"کانال رسمی = {raw}",
    )
    _reply(
        platform,
        chat_id,
        _Screen(
            text=(
                f"✅ کانال رسمی ذخیره شد: {raw}\n\n"
                "برای اجباری کردن عضویت، دکمه «📢 عضویت اجباری کانال» را بزنید."
            ),
            buttons=_with_back(panel_menu_buttons(user_id=user_id, platform=platform)),
        ),
    )


def _consume_log_channel(*, platform: str, chat_id: str, user_id: str, value: str) -> None:
    """Store the channel id the owner just typed (validated) and re-render.

    Args:
        platform: Platform name.
        chat_id: Chat to answer in.
        user_id: Owner answering (recorded as ``updated_by``).
        value: Raw channel id (``-100…`` or ``@handle``).

    A malformed id is refused with the shared Persian error and the current
    configuration stays untouched (nothing mutates unlogged).
    """
    from apps.adminpanel.restrictions import audit
    from apps.core.system_config import ConfigError
    from apps.logs import channel

    try:
        channel.set_settings({"channel_id": value}, updated_by=user_id)
    except ConfigError:
        _reply(
            platform,
            chat_id,
            _Screen(text="❌ شناسه کانال قابل ثبت نیست.", buttons=_with_back([])),
        )
        return
    audit(
        notify=True,
        admin_id=user_id,
        platform=platform,
        action="logs_cfg",
        target_id="log_channel",
        reason=AUDIT_REASON,
        detail={"channel_id": value},
    )
    _reply(
        platform,
        chat_id,
        _logs_screen(platform=platform, user_id=user_id, note="✅ شناسه کانال ثبت شد."),
    )


def consume_prompt(*, platform: str, chat_id: str, user_id: str, text: str) -> bool:
    """Feed the next plain-text message to an armed panel prompt.

    The bridge text router calls this right after the command branch and
    *before* any menu-label handling, so the owner's answer is never eaten by
    another feature.

    Args:
        platform: Platform the message arrived on.
        chat_id: Chat to answer in.
        user_id: Sender id.
        text: The message body.

    Returns:
        ``True`` when a prompt was armed for this owner and the message was
        consumed; ``False`` when nothing was armed or the sender is not the
        owner (the message then flows on to the other handlers).

    The pending state is popped **before** the text is handled, so a second
    message is never swallowed by a finished prompt. Empty/whitespace text is
    answered with :data:`EMPTY_TEXT_REPLY` and the state is *kept* — a typo
    must not cancel the prompt. State is in-memory: it is cleared on process
    restart, which is acceptable for an owner-only convenience.
    """
    key = _prompt_key(platform, user_id)
    state = _PENDING.get(key)
    if state is None:
        return False
    if not is_main_admin(str(user_id), platform):
        return False
    value = str(text or "").strip()
    if not value:
        _reply(platform, chat_id, _Screen(text=EMPTY_TEXT_REPLY))
        return True
    _PENDING.pop(key, None)
    if state == PROMPT_AI_KEY:
        _consume_ai_key(platform=platform, chat_id=chat_id, user_id=user_id, value=value)
    elif state == PROMPT_CRM_USER:
        _reply(platform, chat_id, _user_card(uid=value, platform=platform))
    elif state == PROMPT_LOG_CHANNEL:
        _consume_log_channel(platform=platform, chat_id=chat_id, user_id=user_id, value=value)
    elif state == PROMPT_JOIN_CHANNEL:
        _consume_join_channel(platform=platform, chat_id=chat_id, user_id=user_id, value=value)
    elif state == PROMPT_ADMIN_ADD:
        _consume_admin_add(platform=platform, chat_id=chat_id, user_id=user_id, value=value)
    else:  # pragma: no cover - only the constants above are ever armed
        logger.warning("Unknown panel prompt state %r", state)
    return True
