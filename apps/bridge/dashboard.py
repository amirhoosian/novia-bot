"""User dashboard screens behind the ``user:`` callbacks (``MENU_V2`` keys).

The reply keys open *dashboards*, not raw commands:

* 📦 خرید اشتراک و پلن‌ها → subscription status + wallet balance + the
  buyable tiers. Picking a tier **auto-checks the balance** and presents the
  inline checkout options (wallet pay / card / recharge);
* 💳 کیف پول من → balance, the latest transactions and quick top-up rows;
* 📩 پشتیبانی و ثبت تیکت → the clean ticket prompt (the parent menu is
  retired first, so the chat keeps only the prompt).

Every screen is a *panel*: it renders through
:func:`apps.bridge.nav.show_screen` carrying the ``❌ بستن`` row, so
:func:`apps.bridge.uistate.remember_render` records it in the FSM and the
universal close action (``user:close``) deletes it again.

``user:`` is deliberately one router, like ``adm:``. These screens are
reachable by every user — nothing administrative lives here, which is what
keeps the RBAC line clean: admin data exists only behind ``adm:``.
"""

from __future__ import annotations

import logging

from config.feature_flags import FEATURE_FLAGS

from . import keyboards as kb
from .callbacks import register_callback

logger = logging.getLogger(__name__)

#: ``callback_data`` prefix routed to this module.
USER_PREFIX = "user:"

#: Quick top-up amounts offered on the wallet / checkout screens (rials).
TOPUP_AMOUNTS: tuple[int, ...] = (100_000, 200_000, 500_000)

#: Honest reply for a press the current flag set cannot serve.
INACTIVE = "این دکمه هنوز فعال نشده است."


def _answer(
    platform: str, callback_query_id: str, text: str = "", *, show_alert: bool = False
) -> None:
    """Stop the button spinner (optionally with a toast); best-effort.

    Args:
        platform: Platform name.
        callback_query_id: Id used to acknowledge the press.
        text: Toast body (empty clears the spinner silently).
        show_alert: Show a modal alert instead of a toast.
    """
    if not callback_query_id:
        return
    try:
        from apps.platforms.registry import get_connector

        connector = get_connector(platform)
        try:
            connector.answer_callback_query(callback_query_id, text, show_alert=show_alert)
        except TypeError:  # pragma: no cover - stub connectors without the kwarg
            connector.answer_callback_query(callback_query_id, text)
    except Exception:  # pragma: no cover - a missing toast is cosmetic
        logger.debug("Could not answer callback query", exc_info=True)


def _target(chat_id: str, user_id: str) -> str:
    """Chat to answer in — the press's chat, falling back to the private one."""
    return str(chat_id or user_id)


def _show(
    platform: str,
    chat_id: str,
    message_id: str,
    text: str,
    rows: list[list[tuple[str, str]]],
    *,
    user_id: str = "",
) -> None:
    """Render a dashboard screen (edit-in-place, or a fresh recorded panel).

    Args:
        platform: Platform name.
        chat_id: Chat to render in.
        message_id: Pressed message to edit; empty sends a new one.
        text: Screen body.
        rows: Button rows (the ``❌ بستن`` row is appended here).
        user_id: Who opened the screen (recorded in the FSM row).
    """
    from apps.platforms.bale import build_inline_markup

    from .nav import show_screen

    show_screen(
        platform=platform,
        chat_id=chat_id,
        screen=kb.HOME,
        text=text,
        markup=build_inline_markup(kb.with_close(rows)),
        message_id=str(message_id or ""),
        user_id=str(user_id or ""),
    )


def _status_line(user_id: str, platform: str) -> str:
    """One-line subscription status for the dashboard headers.

    Args:
        user_id: Caller id.
        platform: Platform name.

    Returns:
        Persian status line (no subscription / expired / active-until-date).
    """
    from apps.subscriptions.services import SubscriptionService

    subscription = SubscriptionService.get(user_id=user_id, platform=platform)
    if subscription is None:
        return "❌ اشتراکی فعال ندارید"
    if not subscription.is_valid:
        return "⏳ اشتراک منقضی شده است"
    title = subscription.plan.title if subscription.plan else "—"
    if subscription.expires_at:
        return f"✅ {title} — تا {subscription.expires_at.strftime('%Y-%m-%d')}"
    return f"✅ {title}"


def wallet_text(user_id: str, platform: str) -> str:
    """Build the 💳 کیف پول من body: balance + latest transactions.

    Args:
        user_id: Caller id.
        platform: Platform name.

    Returns:
        The Persian screen text.
    """
    from apps.wallet.services import WalletService

    balance = WalletService.balance_of(user_id=user_id, platform=platform)
    lines = [
        "💳 کیف پول من",
        "━━━━━━━━━━━━━━━━━",
        f"💰 موجودی فعلی: {balance:,} ریال",
        "",
        "📄 آخرین تراکنش‌ها:",
    ]
    transactions = WalletService.history(user_id=user_id, platform=platform, limit=5)
    if not transactions:
        lines.append("هنوز تراکنشی ثبت نشده است.")
    for txn in transactions:
        sign = "+" if txn.amount >= 0 else "-"
        date = txn.created_at.strftime("%m-%d")
        lines.append(f"{sign}{abs(txn.amount):,} ریال — {txn.description[:40]} ({date})")
    return "\n".join(lines)


def wallet_rows() -> list[list[tuple[str, str]]]:
    """Buttons of the wallet dashboard: quick top-up, history, plans.

    Returns:
        Button rows (without the close row — :func:`_show` adds it).
    """
    rows = [
        [
            ("⬆️ 100,000 ریال", f"{USER_PREFIX}topup:{TOPUP_AMOUNTS[0]}"),
            ("⬆️ 200,000 ریال", f"{USER_PREFIX}topup:{TOPUP_AMOUNTS[1]}"),
        ],
        [("⬆️ 500,000 ریال", f"{USER_PREFIX}topup:{TOPUP_AMOUNTS[2]}")],
        [
            ("📄 همه تراکنش‌ها", "nav:history"),
            ("📦 خرید اشتراک", f"{USER_PREFIX}plans"),
        ],
    ]
    return [*rows, kb.back_home()]


def plans_text(user_id: str, platform: str) -> str:
    """Build the 📦 پلن‌ها body: status + balance + the buyable tiers.

    Args:
        user_id: Caller id.
        platform: Platform name.

    Returns:
        The Persian screen text.
    """
    from apps.subscriptions.services import SubscriptionService
    from apps.wallet.services import WalletService

    balance = WalletService.balance_of(user_id=user_id, platform=platform)
    lines = [
        "📦 خرید اشتراک & پلن‌ها",
        "━━━━━━━━━━━━━━━━━",
        f"⭐ وضعیت اشتراک: {_status_line(user_id, platform)}",
        f"💳 موجودی کیف پول: {balance:,} ریال",
        "",
        "یک پلن را انتخاب کنید:",
    ]
    plans = SubscriptionService.active_plans()
    if not plans:
        lines.append("🚧 فهرست پلن‌ها هنوز آماده نشده است.")
    for plan in plans:
        price = "رایگان" if plan.is_free else f"{plan.price:,} ریال"
        lines.append(f"• {plan.title} — {price} ({plan.duration_days} روز)")
    return "\n".join(lines)


def plans_rows() -> list[list[tuple[str, str]]]:
    """Tier buttons — one per active plan, plus status/wallet shortcuts.

    Returns:
        Button rows (without the close row — :func:`_show` adds it).
    """
    from apps.subscriptions.services import SubscriptionService

    rows = [
        [(f"🛒 {plan.title}", f"{USER_PREFIX}plan:{plan.code}")]
        for plan in SubscriptionService.active_plans()
    ]
    rows.append(
        [
            ("⭐ اشتراک من", "nav:mysub"),
            ("💳 کیف پول من", f"{USER_PREFIX}wallet"),
        ]
    )
    return [*rows, kb.back_home()]


def show_wallet(handler, chat_id: str, user_id: str, message_id: str = "") -> None:
    """Open the wallet dashboard (reply key 💳 کیف پول من or ``user:wallet``).

    Falls back to a plain message when no connector can render the panel
    (e.g. the platform is disabled) — the balance must still land.

    Args:
        handler: Command handler (provides the platform name).
        chat_id: Chat to render in.
        user_id: Caller id.
        message_id: Message to edit in place; empty sends a fresh panel.
    """
    text = wallet_text(user_id, handler.platform_name)
    try:
        _show(handler.platform_name, chat_id, message_id, text, wallet_rows(), user_id=user_id)
    except Exception:  # pragma: no cover - a disabled platform still answers
        logger.debug("Could not render the wallet dashboard", exc_info=True)
        handler.send_message(chat_id, text)


def show_plans(handler, chat_id: str, user_id: str, message_id: str = "") -> None:
    """Open the plans dashboard (reply key 📦 or ``user:plans``).

    Falls back to a plain message when no connector can render the panel.

    Args:
        handler: Command handler (provides the platform name).
        chat_id: Chat to render in.
        user_id: Caller id.
        message_id: Message to edit in place; empty sends a fresh panel.
    """
    text = plans_text(user_id, handler.platform_name)
    try:
        _show(handler.platform_name, chat_id, message_id, text, plans_rows(), user_id=user_id)
    except Exception:  # pragma: no cover - a disabled platform still answers
        logger.debug("Could not render the plans dashboard", exc_info=True)
        handler.send_message(chat_id, text)


def _checkout_screen(
    platform: str,
    chat_id: str,
    message_id: str,
    user_id: str,
    plan,
    quote,
    balance: int,
) -> None:
    """Render the plan checkout screen (balance checked inline).

    Shows the discounted price, the current balance and — depending on the
    balance — the recharge/checkout combination that makes sense:

    * free quote → a single "activate" button;
    * balance covers it → pay from wallet *and* card-to-card;
    * balance too low → recharge first *and* card-to-card.

    Args:
        platform: Platform name.
        chat_id: Chat to render in.
        message_id: Pressed message to edit.
        user_id: Buyer id.
        plan: The chosen :class:`~apps.subscriptions.models.Plan`.
        quote: Priced :class:`~apps.subscriptions.services.Quote`.
        balance: Current wallet balance in rials.
    """
    final = int(quote.final_price)
    lines = [
        f"🛒 {plan.title}",
        "━━━━━━━━━━━━━━━━━",
        f"📦 مدت: {plan.duration_days} روز",
        f"💸 قیمت نهایی: {final:,} ریال",
    ]
    if quote.discount_amount:
        lines.append(f"🎁 تخفیف اعمال‌شده: {quote.discount_amount:,} ریال")
    lines += ["", f"💳 موجودی کیف پول شما: {balance:,} ریال"]

    rows: list[list[tuple[str, str]]] = []
    if quote.is_free:
        rows.append([("✅ فعال‌سازی رایگان", f"{USER_PREFIX}buy:{plan.code}")])
    elif balance >= final:
        rows.append([(f"💳 پرداخت از کیف پول ({final:,} ریال)", f"{USER_PREFIX}buy:{plan.code}")])
        rows.append([("🧾 کارت به کارت", f"{USER_PREFIX}card:{plan.code}")])
    else:
        rows.append([("⬆️ شارژ کیف پول و خرید", f"{USER_PREFIX}topup")])
        rows.append([("🧾 خرید با کارت به کارت", f"{USER_PREFIX}card:{plan.code}")])
    rows.append([("📦 همه پلن‌ها", f"{USER_PREFIX}plans")])
    _show(platform, chat_id, message_id, "\n".join(lines), rows, user_id=user_id)


def _success_screen(platform: str, chat_id: str, message_id: str, user_id: str, plan) -> None:
    """Render the "subscription is active" confirmation after a purchase.

    Args:
        platform: Platform name.
        chat_id: Chat to render in.
        message_id: Pressed message to edit.
        user_id: Buyer id.
        plan: The activated plan.
    """
    from apps.subscriptions.services import SubscriptionService

    subscription = SubscriptionService.get(user_id=user_id, platform=platform)
    expiry = "—"
    if subscription is not None and subscription.expires_at:
        expiry = subscription.expires_at.strftime("%Y-%m-%d")
    lines = [
        "✅ اشتراک فعال شد",
        "━━━━━━━━━━━━━━━━━",
        f"📦 {plan.title} — {plan.duration_days} روز",
        f"⏳ پایان اعتبار: {expiry}",
    ]
    rows = [
        [("⭐ اشتراک من", "nav:mysub"), ("📦 پلن‌ها", f"{USER_PREFIX}plans")],
    ]
    _show(platform, chat_id, message_id, "\n".join(lines), [*rows, kb.back_home()], user_id=user_id)


def _sales_gate(user_id: str, platform: str) -> bool:
    """Mirror the /subscribe sales window (owner bypasses it).

    Args:
        user_id: Buyer id.
        platform: Platform name.

    Returns:
        ``True`` when selling is allowed for this user.
    """
    from apps.core import bot_settings
    from apps.core.permissions import is_main_admin

    return bool(bot_settings.sales_open() or is_main_admin(user_id, platform))


def _plan_or_alert(
    platform: str, callback_query_id: str, chat_id: str, user_id: str, plan_code: str
):
    """Look a plan up, answering an alert when it does not exist.

    Args:
        platform: Platform name.
        callback_query_id: Press to answer.
        chat_id: Chat to fall back to.
        user_id: Caller id.
        plan_code: ``user:plan:<code>`` suffix.

    Returns:
        The active plan, or ``None`` when there is nothing to show.
    """
    from apps.subscriptions.services import SubscriptionService

    plan = SubscriptionService.get_plan(plan_code)
    if plan is None or not plan.is_active:
        _answer(platform, callback_query_id, "چنین پلنی پیدا نشد.", show_alert=True)
        return None
    return plan


def _checkout(
    platform: str,
    chat_id: str,
    message_id: str,
    user_id: str,
    plan_code: str,
    callback_query_id: str,
) -> None:
    """``user:plan:<code>`` — price the tier and offer the checkout options."""
    plan = _plan_or_alert(platform, callback_query_id, chat_id, user_id, plan_code)
    if plan is None:
        return
    from apps.subscriptions.services import SubscriptionService
    from apps.wallet.services import WalletService

    quote = SubscriptionService.quote(user_id=user_id, plan=plan)
    balance = WalletService.balance_of(user_id=user_id, platform=platform)
    _answer(platform, callback_query_id, "")
    _checkout_screen(platform, chat_id, message_id, user_id, plan, quote, balance)


def _buy(
    platform: str,
    chat_id: str,
    message_id: str,
    user_id: str,
    plan_code: str,
    callback_query_id: str,
) -> None:
    """``user:buy:<code>`` — pay from the wallet (withdraw + activate, atomic)."""
    plan = _plan_or_alert(platform, callback_query_id, chat_id, user_id, plan_code)
    if plan is None:
        return
    from django.db import transaction

    from apps.subscriptions.services import SubscriptionService
    from apps.wallet.services import WalletError, WalletService

    if not _sales_gate(user_id, platform):
        _answer(platform, callback_query_id, "⏸ فروش در حال حاضر بسته است.", show_alert=True)
        return

    quote = SubscriptionService.quote(user_id=user_id, plan=plan)
    if quote.is_free:
        SubscriptionService.activate(user_id=user_id, plan=plan, platform=platform, source="free")
        _answer(platform, callback_query_id, "✅ اشتراک فعال شد.")
        _success_screen(platform, chat_id, message_id, user_id, plan)
        return

    try:
        with transaction.atomic():
            WalletService.withdraw(
                user_id=user_id,
                amount=quote.final_price,
                platform=platform,
                description=f"خرید اشتراک {plan.title}",
                performed_by=user_id,
            )
            SubscriptionService.activate(
                user_id=user_id, plan=plan, platform=platform, source="wallet"
            )
    except WalletError:
        balance = WalletService.balance_of(user_id=user_id, platform=platform)
        _answer(platform, callback_query_id, "موجودی کیف پول کافی نیست.", show_alert=True)
        _checkout_screen(platform, chat_id, message_id, user_id, plan, quote, balance)
        return
    _answer(platform, callback_query_id, "✅ خرید انجام شد.")
    _success_screen(platform, chat_id, message_id, user_id, plan)


def _card(
    platform: str,
    chat_id: str,
    message_id: str,
    user_id: str,
    plan_code: str,
    callback_query_id: str,
) -> None:
    """``user:card:<code>`` — the card-to-card checkout for one tier."""
    plan = _plan_or_alert(platform, callback_query_id, chat_id, user_id, plan_code)
    if plan is None:
        return
    from .commands import get_command_handler

    handler = get_command_handler(platform)
    if handler is None:  # pragma: no cover - platform always registered in v1
        _answer(platform, callback_query_id, INACTIVE, show_alert=True)
        return
    if not _sales_gate(user_id, platform):
        _answer(platform, callback_query_id, "⏸ فروش در حال حاضر بسته است.", show_alert=True)
        return

    from apps.subscriptions.services import SubscriptionService

    if plan.is_free:
        SubscriptionService.activate(user_id=user_id, plan=plan, platform=platform, source="free")
        _answer(platform, callback_query_id, "✅ اشتراک فعال شد.")
        _success_screen(platform, chat_id, message_id, user_id, plan)
        return

    quote = SubscriptionService.quote(user_id=user_id, plan=plan)
    from apps.payments.commands import start_card_payment

    start_card_payment(handler, chat_id, user_id, plan, quote)
    _answer(platform, callback_query_id, "")
    _show(
        platform,
        chat_id,
        message_id,
        "🧾 کارت به کارت\n"
        "━━━━━━━━━━━━━━━━━\n"
        "شماره کارت و مبلغ در پیام بعدی آمد.\n"
        "پس از واریز، تصویر رسید را بفرستید تا فعال‌سازی انجام شود.",
        [[("📦 همه پلن‌ها", f"{USER_PREFIX}plans")], kb.back_home()],
        user_id=user_id,
    )


def _topup_options(platform: str, chat_id: str, message_id: str, user_id: str) -> None:
    """``user:topup`` — balance, quick amounts and the card details to pay."""
    from apps.payments.models import CardInfo
    from apps.wallet.services import WalletService

    balance = WalletService.balance_of(user_id=user_id, platform=platform)
    lines = [
        "⬆️ شارژ کیف پول",
        "━━━━━━━━━━━━━━━━━",
        f"💳 موجودی فعلی: {balance:,} ریال",
        "",
        "یک مبلغ را انتخاب کنید:",
    ]
    rows: list[list[tuple[str, str]]] = [
        [(f"⬆️ {amount:,} ریال", f"{USER_PREFIX}topup:{amount}") for amount in TOPUP_AMOUNTS[:2]],
        [(f"⬆️ {TOPUP_AMOUNTS[2]:,} ریال", f"{USER_PREFIX}topup:{TOPUP_AMOUNTS[2]}")],
    ]
    card = CardInfo.active()
    if card:
        lines += [
            "",
            f"بانک: {card.bank_name or '—'}",
            f"کارت: {card.card_number}",
            f"به نام: {card.card_holder}",
        ]
    else:
        lines += ["", "کارت بانکی هنوز تنظیم نشده است؛ با پشتیبانی در تماس باشید."]
    lines += ["", "پس از واریز، تصویر رسید را بفرستید."]
    rows.append([("📦 خرید اشتراک", f"{USER_PREFIX}plans"), ("🏠 منوی اصلی", "nav:home")])
    _show(platform, chat_id, message_id, "\n".join(lines), rows, user_id=user_id)


def _topup_amount(
    platform: str,
    chat_id: str,
    message_id: str,
    user_id: str,
    amount: int,
    handler,
) -> None:
    """``user:topup:<amount>`` — arm the receipt step for one amount."""
    handler.handle_topup(chat_id, user_id, f"/topup {amount}")
    _show(
        platform,
        chat_id,
        message_id,
        "⏳ در انتظار رسید\n"
        "━━━━━━━━━━━━━━━━━\n"
        f"درخواست شارژ {amount:,} ریال ثبت شد.\n"
        "حالا تصویر رسید واریز را بفرستید.",
        [
            [("⬆️ مبلغ دیگر", f"{USER_PREFIX}topup")],
        ],
        user_id=user_id,
    )


def _support(platform: str, chat_id: str, message_id: str, user_id: str, handler) -> None:
    """``user:support`` — retire the parent menu, then the ticket prompt."""
    from apps.support.commands import handle_support_menu_label

    from .uistate import retire_message

    # Rule: the menu that offered the workflow must not outlive it.
    retire_message(platform, chat_id, message_id)
    handle_support_menu_label(handler, chat_id, user_id, "📩 پشتیبانی")


def handle_user_callback(
    *,
    platform: str,
    callback_data: str,
    callback_query_id: str,
    user_id: str,
    chat_id: str,
    message_id: str = "",
) -> None:
    """Route a ``user:`` press (the dashboards + the universal close).

    ``user:close`` is served *before* the flag gate: a close button that
    survived a flag toggle must still close its message. Every other token
    needs ``USER_DASHBOARDS``.

    Args:
        platform: Platform name.
        callback_data: Raw ``callback_data`` (``user:<rest>``).
        callback_query_id: Id used to acknowledge the press.
        user_id: Id of the user who pressed.
        chat_id: Chat the button belongs to.
        message_id: Message carrying the button, when known.
    """
    rest = callback_data[len(USER_PREFIX) :]
    target = _target(chat_id, user_id)

    if rest == "close":
        from apps.files.commands import PendingActionStore

        from .uistate import close_panel

        _answer(platform, callback_query_id, "")
        close_panel(platform, target, message_id, user_id=user_id)
        # Also clear any pending file tool action for this user
        PendingActionStore.clear(platform, user_id)
        return

    if not FEATURE_FLAGS["USER_DASHBOARDS"]:
        # [DISABLED:USER_DASHBOARDS] dashboards render nothing; the press is
        # answered honestly instead of dying silently.
        # Re-enable: FEATURE_USER_DASHBOARDS=true
        _answer(platform, callback_query_id, INACTIVE, show_alert=True)
        return

    from .commands import get_command_handler

    handler = get_command_handler(platform)
    if handler is None:  # pragma: no cover - platform always registered in v1
        _answer(platform, callback_query_id, INACTIVE, show_alert=True)
        return

    if rest in ("", "wallet"):
        _answer(platform, callback_query_id, "")
        show_wallet(handler, target, user_id, message_id)
        return
    if rest == "plans":
        _answer(platform, callback_query_id, "")
        show_plans(handler, target, user_id, message_id)
        return
    if rest.startswith("plan:"):
        _checkout(platform, target, message_id, user_id, rest.split(":", 1)[1], callback_query_id)
        return
    if rest.startswith("buy:"):
        _buy(platform, target, message_id, user_id, rest.split(":", 1)[1], callback_query_id)
        return
    if rest.startswith("card:"):
        _card(platform, target, message_id, user_id, rest.split(":", 1)[1], callback_query_id)
        return
    if rest == "topup":
        _answer(platform, callback_query_id, "")
        _topup_options(platform, target, message_id, user_id)
        return
    if rest.startswith("topup:"):
        raw = rest.split(":", 1)[1]
        amount = int(raw) if raw.isdigit() else 0
        if amount <= 0:
            _answer(platform, callback_query_id, INACTIVE, show_alert=True)
            return
        _answer(platform, callback_query_id, "")
        _topup_amount(platform, target, message_id, user_id, amount, handler)
        return
    if rest == "support":
        _answer(platform, callback_query_id, "")
        _support(platform, target, message_id, user_id, handler)
        return

    _answer(platform, callback_query_id, INACTIVE, show_alert=True)


def register() -> None:
    """Register the ``user:`` callback router (idempotent)."""
    register_callback(USER_PREFIX, handle_user_callback)


register()


__all__ = [
    "INACTIVE",
    "TOPUP_AMOUNTS",
    "USER_PREFIX",
    "handle_user_callback",
    "plans_rows",
    "plans_text",
    "register",
    "show_plans",
    "show_wallet",
    "wallet_rows",
    "wallet_text",
]
