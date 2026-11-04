"""Admin command handlers.

They receive the command text and reply through the platform handler, keeping
the command layer in ``apps/bridge`` thin.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from apps.core.permissions import is_main_admin, main_admin_id
from config.feature_flags import FEATURE_FLAGS

from . import rbac, restrictions
from .guards import deny as _deny
from .guards import require as _require
from .keyboards import admin_keyboard, admin_menu_text, approval_buttons, legacy_menu_permissions
from .models import CriticalAction
from .services import AdminError, AdminService

if TYPE_CHECKING:  # pragma: no cover - typing only
    from apps.bridge.commands import CommandHandler

logger = logging.getLogger(__name__)


def _ask_approval(
    handler: CommandHandler,
    chat_id: str,
    *,
    action: str,
    requested_by: str,
    description: str,
    payload: dict,
) -> None:
    """Queue a critical action and notify the main admin with the buttons."""
    approval = AdminService.request_approval(
        action=action,
        requested_by=requested_by,
        description=description,
        payload=payload,
        platform=handler.platform_name,
    )
    from apps.platforms.registry import get_connector

    text = AdminService.approval_text(approval)
    try:
        get_connector(handler.platform_name).send_inline_keyboard(
            str(main_admin_id(handler.platform_name)), text, approval_buttons(approval.pk)
        )
    except Exception:  # pragma: no cover - network errors must not crash the bot
        logger.exception("Could not send approval request")
        handler.send_message(chat_id, "⚠️ ارسال درخواست تایید به مدیر اصلی ممکن نشد.")
    handler.send_message(chat_id, "📨 درخواست شما برای مدیر اصلی ارسال شد و در انتظار تایید است.")


def handle_admin(handler: CommandHandler, chat_id: str, user_id: str, _cmd: str) -> None:
    """``/admin`` — open the admin panel with the caller's keyboard.

    The main admin gets the **native inline glass-button panel**
    (``send_inline_keyboard`` + the ``adm:`` router) whenever the
    ``ADMIN_INLINE`` flag is on; sub-admins and every other case keep the
    legacy reply-keyboard menu unchanged. A transport failure falls back to
    the legacy menu so ``/admin`` never answers with silence.
    """
    from .services import AdminService

    if not AdminService.is_admin(user_id, platform=handler.platform_name):
        _deny(handler, chat_id)
        return
    if FEATURE_FLAGS["ADMIN_INLINE"] and is_main_admin(user_id, handler.platform_name):
        from apps.platforms.registry import get_connector

        from . import panel

        buttons = panel.panel_menu_buttons(user_id=user_id, platform=handler.platform_name)
        try:
            result = get_connector(handler.platform_name).send_inline_keyboard(
                chat_id, panel.panel_text(), buttons
            )
            # Record the panel in the single-active-panel FSM (flag-aware),
            # so the reply keys and ❌ بستن can remove it later.
            if isinstance(result, dict):
                from apps.bridge.uistate import remember_render
                from apps.platforms.bale import build_inline_markup

                remember_render(
                    handler.platform_name,
                    chat_id,
                    result.get("message_id", ""),
                    build_inline_markup(buttons),
                    user_id=str(user_id),
                )
            return
        except Exception:  # pragma: no cover - network errors must not swallow the command
            logger.exception("Could not send the inline admin panel; using the legacy menu")
    record = AdminService.get(user_id, platform=handler.platform_name)
    if is_main_admin(user_id, handler.platform_name):
        permissions = None
    elif record is not None:
        from .permissions import effective_admin_permissions

        permissions = legacy_menu_permissions(effective_admin_permissions(record))
    else:
        permissions = []
    handler.send_message(chat_id, admin_menu_text(permissions))
    try:
        from apps.platforms.registry import get_connector

        get_connector(handler.platform_name).send_message_with_keyboard(
            str(chat_id), "منوی مدیریت:", admin_keyboard(permissions)
        )
    except Exception:  # pragma: no cover
        logger.exception("Could not send admin keyboard")


def handle_admin_menu_text(handler: CommandHandler, chat_id: str, user_id: str, text: str) -> bool:
    """Handle a pressed admin-menu button label.

    Args:
        handler: Command handler.
        chat_id: Chat id.
        user_id: Caller id.
        text: The pressed label (e.g. ``📊 آمار``).

    Returns:
        ``True`` when the label was an admin button and has been handled.
    """
    from .keyboards import permission_keys_from_labels

    keys = permission_keys_from_labels([text.strip()])
    if not keys:
        return False
    key = keys[0]
    if not _require(handler, chat_id, user_id, key):
        return True
    if key == "payments":
        from apps.payments.commands import handle_admin_payments

        handle_admin_payments(handler, chat_id, user_id)
        return True
    section = ADMIN_SECTIONS.get(key)
    if section is None:
        return True
    result = section(chat_id, user_id, key)
    if isinstance(result, tuple):
        # The section brings its own glass buttons (the ticket list does).
        text, markup = result
        handler.send_screen(chat_id, text, None, markup=markup)
    else:
        handler.send_message(chat_id, result)
    return True


def _section_stats(_chat_id: str, _user_id: str, _key: str) -> str:
    return AdminService.overview()


def _section_plans(_chat_id: str, _user_id: str, _key: str) -> str:
    from apps.subscriptions.services import SubscriptionService

    plans = SubscriptionService.active_plans()
    if not plans:
        return "📦 هنوز پلنی ثبت نشده است."
    lines = ["📦 پلن‌ها:"]
    for plan in plans:
        lines.append(
            f"• {plan.title} — {plan.price:,} ریال / {plan.duration_days} روز (کد: {plan.code})"
        )
    return "\n".join(lines)


def _section_admins(chat_id: str, _user_id: str, _key: str) -> str:
    admins = AdminService.list_admins()
    if not admins:
        return "🛡 هیچ مدیری ثبت نشده است."
    lines = ["🛡 مدیران:"]
    for admin in admins:
        perms = "دسترسی کامل" if admin.is_main else (", ".join(admin.permissions) or "بدون دسترسی")
        lines.append(f"• {admin.user_id} ({admin.get_role_display()}) — {perms}")
    lines.append("")
    lines.append("افزودن مدیر: /admin_add «شناسه» «دسترسی‌ها»")
    return "\n".join(lines)


def _section_discounts(_chat_id: str, _user_id: str, _key: str) -> str:
    from apps.subscriptions.models import Discount

    rows = Discount.objects.all()[:20]
    if not rows:
        return "🎁 تخفیفی ثبت نشده است. ساخت: /admin_discount «کد» «درصد»"
    lines = ["🎁 تخفیف‌ها:"]
    for row in rows:
        lines.append(f"• {row.code} — {row.percent}٪ (فعال: {row.is_active})")
    return "\n".join(lines)


def _section_wallet(_chat_id: str, user_id: str, _key: str) -> str:
    from apps.core.permissions import default_platform
    from apps.wallet.services import WalletService

    balance = WalletService.balance_of(user_id=user_id, platform=default_platform())
    return (
        "👛 بخش کیف پول\n\n"
        f"موجودی شما: {balance:,} ریال\n"
        "• واریز به کاربر: /deposit «شناسه» «مبلغ»\n"
        "• تاریخچه: /history"
    )


def _section_users(_chat_id: str, _user_id: str, _key: str) -> str:
    from apps.payments.models import Payment
    from apps.subscriptions.models import Subscription
    from apps.wallet.models import Wallet

    return (
        "👥 بخش کاربران\n\n"
        f"کیف پول‌ها: {Wallet.objects.count()}\n"
        f"اشتراک‌ها: {Subscription.objects.count()}\n"
        f"پرداخت‌ها: {Payment.objects.count()}\n\n"
        "• اطلاعات کاربر: /admin_user_info «شناسه»"
    )


def _section_subscriptions(_chat_id: str, _user_id: str, _key: str) -> str:
    from apps.subscriptions.services import SubscriptionService

    return "⭐ بخش اشتراک\n\n" + (
        f"فعال: {SubscriptionService.stats()['active']}\n"
        "• تغییر وضعیت: /admin_toggle_subscription «شناسه»"
    )


def _section_broadcast(_chat_id: str, _user_id: str, _key: str) -> str:
    return "📣 بخش پیام\n\nارسال پیام همگانی: /admin_broadcast «متن»"


def _section_settings(chat_id: str, _user_id: str, _key: str) -> str:
    from apps.core.feature_status import status_lines

    return "⚙️ تنظیمات و وضعیت سرویس‌ها\n\n" + "\n".join(status_lines())


def _section_tickets(_chat_id: str, _user_id: str, _key: str) -> tuple[str, dict]:
    """Counts plus the open tickets, each with a button to open it."""
    from apps.support.commands import admin_tickets_panel

    return admin_tickets_panel()


ADMIN_SECTIONS: dict[str, Callable[..., str | tuple[str, dict]]] = {
    "stats": _section_stats,
    "users": _section_users,
    "wallet": _section_wallet,
    "subscription": _section_subscriptions,
    "discount": _section_discounts,
    "plans": _section_plans,
    "admins": _section_admins,
    "broadcast": _section_broadcast,
    "settings": _section_settings,
    "tickets": _section_tickets,
}


# ---------------------------------------------------------------------------
# Critical actions — executed directly by the main admin, queued for sub-admins
# ---------------------------------------------------------------------------


def handle_admin_add(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_add <user_id> [permissions]`` — add a sub-admin."""
    if not rbac.can(user_id, "manage_admins", platform=handler.platform_name):
        handler.send_message(chat_id, rbac.deny_message("manage_admins"))
        return
    parts = cmd.split()
    if len(parts) < 2:
        handler.send_message(
            chat_id,
            "ℹ️ نحوه استفاده:\n/admin_add «شناسه» [دسترسی‌ها]\n\n"
            "مثال: /admin_add 123456 stats,wallet\n"
            "تفکیکی: /admin_add 123456 users.view,wallet.adjust",
        )
        return
    target = parts[1]
    perms = parts[2] if len(parts) > 2 else ""
    from .auth import AdminAuth, AuthorizationError
    from .domain import AdminService as DomainAdminService

    identity = AdminAuth.resolve(user_id=str(user_id), platform=handler.platform_name)
    try:
        admin = DomainAdminService.add_admin(
            actor=identity,
            user_id=target,
            permissions=perms,
            reason="افزودن مدیر از فرمان ادمین",
        )
    except (AdminError, AuthorizationError) as exc:
        handler.send_message(chat_id, f"❌ {exc}")
        return
    if admin:
        handler.send_message(
            chat_id,
            f"✅ مدیر {admin['user_id']} اضافه شد.\n"
            f"دسترسی‌ها: {', '.join(admin['permissions']) or 'هیچ'}",
        )
        return


def handle_admin_remove(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_remove <user_id>`` — remove a sub-admin."""
    if not rbac.can(user_id, "manage_admins", platform=handler.platform_name):
        handler.send_message(chat_id, rbac.deny_message("manage_admins"))
        return
    parts = cmd.split()
    if len(parts) < 2:
        handler.send_message(chat_id, "ℹ️ نحوه استفاده: /admin_remove «شناسه»")
        return
    target = parts[1]
    from .auth import AdminAuth, AuthorizationError
    from .domain import AdminService as DomainAdminService

    try:
        identity = AdminAuth.resolve(user_id=str(user_id), platform=handler.platform_name)
        DomainAdminService.remove_admin(
            actor=identity, user_id=target, reason="حذف مدیر از فرمان ادمین"
        )
        handler.send_message(chat_id, f"✅ مدیر {target} حذف شد.")
    except (AdminError, AuthorizationError) as exc:
        handler.send_message(chat_id, f"❌ {exc}")


def handle_admin_perms(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_perms <user_id> <permissions>`` — change a sub-admin's access."""
    if not rbac.can(user_id, "manage_admins", platform=handler.platform_name):
        handler.send_message(chat_id, rbac.deny_message("manage_admins"))
        return
    parts = cmd.split()
    if len(parts) < 3:
        handler.send_message(
            chat_id,
            "ℹ️ نحوه استفاده:\n/admin_perms «شناسه» «دسترسی‌ها»\n\n"
            "مثال: /admin_perms 123456 stats,wallet\n"
            "تفکیکی: /admin_perms 123456 users.view,wallet.adjust\n"
            "برای حذف همه دسترسی‌ها: /admin_perms 123456 -",
        )
        return
    target = parts[1]
    perms = " ".join(parts[2:])
    if perms.strip() == "-":
        perms = ""
    from .auth import AdminAuth, AuthorizationError
    from .domain import AdminService as DomainAdminService

    try:
        identity = AdminAuth.resolve(user_id=str(user_id), platform=handler.platform_name)
        new_perms = DomainAdminService.set_admin_permissions(
            actor=identity,
            user_id=target,
            permissions=perms,
            reason="تغییر دسترسی مدیر از فرمان ادمین",
        )
        handler.send_message(chat_id, f"✅ دسترسی‌های {target}: {', '.join(new_perms) or 'هیچ'}")
    except (AdminError, AuthorizationError) as exc:
        handler.send_message(chat_id, f"❌ {exc}")


def handle_admin_toggle_subscription(
    handler: CommandHandler, chat_id: str, user_id: str, cmd: str
) -> None:
    """``/admin_toggle_subscription <user_id>`` — activate/deactivate a subscription."""
    parts = cmd.split()
    if len(parts) < 2:
        handler.send_message(chat_id, "ℹ️ نحوه استفاده: /admin_toggle_subscription «شناسه»")
        return
    target = parts[1]
    if not _require(handler, chat_id, user_id, "subscription"):
        return
    if is_main_admin(user_id, handler.platform_name):
        from apps.subscriptions.services import SubscriptionService

        state = SubscriptionService.toggle(user_id=target, platform=handler.platform_name)
        if state is None:
            handler.send_message(chat_id, f"کاربر {target} اشتراکی ندارد.")
            return
        restrictions.audit(
            admin_id=user_id,
            platform=handler.platform_name,
            action="subscription_toggle",
            target_id=target,
            reason="تغییر دستی وضعیت اشتراک",
            detail={"is_active": bool(state)},
            notify=True,
        )
        handler.send_message(chat_id, f"✅ اشتراک {target} {'فعال' if state else 'غیرفعال'} شد.")
        return
    _ask_approval(
        handler,
        chat_id,
        action=CriticalAction.TOGGLE_SUBSCRIPTION,
        requested_by=user_id,
        description=f"تغییر وضعیت اشتراک کاربر {target}",
        payload={"user_id": target},
    )


def handle_admin_broadcast(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_broadcast <text>`` — send a message to every known user."""
    from .auth import AdminAuth

    identity = AdminAuth.resolve(user_id=str(user_id), platform=handler.platform_name)
    if not identity.can("broadcast.send"):
        handler.send_message(chat_id, "⛔️ پیام همگانی فقط برای مدیر اصلی (مالک) است.")
        return
    from .broadcast import broadcast

    text = cmd.split(maxsplit=1)[1].strip() if len(cmd.split(maxsplit=1)) > 1 else ""
    if not text:
        handler.send_message(chat_id, "ℹ️ نحوه استفاده: /admin_broadcast «متن پیام»")
        return
    # The shared service is also what the panel button and the WebApp call, so
    # all three surfaces send identically (and all three are audited).
    sent, failed = broadcast(platform=handler.platform_name, text=text, admin_id=str(user_id))
    handler.send_message(chat_id, f"📣 پیام ارسال شد.\nموفق: {sent}\nناموفق: {failed}")


def handle_admin_plan_create(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_plan_create <code> <title> <price> <days>`` — create a plan."""
    if not rbac.can(user_id, "pricing", platform=handler.platform_name):
        handler.send_message(chat_id, rbac.deny_message("pricing"))
        return
    parts = cmd.split()
    if len(parts) < 5:
        handler.send_message(
            chat_id,
            "ℹ️ نحوه استفاده:\n/admin_plan_create «کد» «عنوان» «قیمت» «روز»\n\n"
            "مثال: /admin_plan_create semester نیم‌سال 200000 180",
        )
        return
    code, title, price, days = parts[1], parts[2], parts[3], parts[4]
    try:
        int(price)
        int(days)
    except ValueError:
        handler.send_message(chat_id, "❌ قیمت و مدت باید عدد باشند.")
        return
    from apps.subscriptions.services import SubscriptionError, SubscriptionService

    try:
        plan = SubscriptionService.create_plan(
            code=code, title=title, price=int(price), duration_days=int(days)
        )
    except SubscriptionError as exc:
        handler.send_message(chat_id, f"❌ {exc}")
        return
    restrictions.audit(
        admin_id=user_id,
        platform=handler.platform_name,
        action="plan_create",
        target_id=plan.code,
        reason="ساخت پلن از فرمان ادمین",
        detail={"price": int(plan.price), "duration_days": int(plan.duration_days)},
        notify=True,
    )
    handler.send_message(chat_id, f"✅ پلن «{plan.title}» ساخته شد (کد: {plan.code}).")


def handle_admin_plan_edit(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_plan_edit <code> <field=value> ...`` — edit a plan."""
    if not rbac.can(user_id, "pricing", platform=handler.platform_name):
        handler.send_message(chat_id, rbac.deny_message("pricing"))
        return
    parts = cmd.split()
    if len(parts) < 3:
        handler.send_message(
            chat_id,
            "ℹ️ نحوه استفاده:\n/admin_plan_edit «کد» «فیلد=مقدار» ...\n\n"
            "مثال: /admin_plan_edit pro price=40000 duration_days=60",
        )
        return
    code = parts[1]
    payload = {}
    for chunk in parts[2:]:
        if "=" not in chunk:
            handler.send_message(chat_id, f"❌ فرمت نامعتبر: {chunk} (باید key=value باشد)")
            return
        key, value = chunk.split("=", 1)
        if key not in {"title", "price", "duration_days", "description"}:
            handler.send_message(chat_id, f"❌ فیلد مجاز نیست: {key}")
            return
        payload[key] = int(value) if key in {"price", "duration_days"} else value
    from apps.subscriptions.services import SubscriptionService

    plan = SubscriptionService.get_plan(code)
    if plan is None:
        handler.send_message(chat_id, "❌ پلن پیدا نشد.")
        return
    before = {
        "title": plan.title,
        "price": int(plan.price),
        "duration_days": int(plan.duration_days),
    }
    for key, value in payload.items():
        setattr(plan, key, value)
    plan.full_clean(exclude=["code"])
    plan.save()
    restrictions.audit(
        admin_id=user_id,
        platform=handler.platform_name,
        action="plan_update",
        target_id=plan.code,
        reason="ویرایش پلن از فرمان ادمین",
        detail={"before": before, "after": dict(payload)},
        notify=True,
    )
    handler.send_message(chat_id, f"✅ پلن «{plan.title}» به‌روزرسانی شد.")


def handle_admin_plan_delete(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_plan_delete <code>`` — delete a plan."""
    if not rbac.can(user_id, "pricing", platform=handler.platform_name):
        handler.send_message(chat_id, rbac.deny_message("pricing"))
        return
    parts = cmd.split()
    if len(parts) < 2:
        handler.send_message(chat_id, "ℹ️ نحوه استفاده: /admin_plan_delete «کد»")
        return
    code = parts[1]
    from apps.subscriptions.models import Plan

    plan = Plan.objects.filter(code=code).first()
    if plan is None:
        handler.send_message(chat_id, "❌ پلن پیدا نشد.")
    elif plan.subscriptions.exists():
        handler.send_message(chat_id, "❌ این پلن برای کاربران فعال است و حذف نمی‌شود.")
    else:
        title, price = plan.title, int(plan.price)
        plan.delete()
        restrictions.audit(
            admin_id=user_id,
            platform=handler.platform_name,
            action="plan_delete",
            target_id=code,
            reason="حذف پلن از فرمان ادمین",
            detail={"title": title, "price": price},
            notify=True,
        )
        handler.send_message(chat_id, f"✅ پلن {code} حذف شد.")


def handle_admin_discount(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_discount <code> <percent> [title]`` — create a discount code."""
    if not rbac.can(user_id, "pricing", platform=handler.platform_name):
        handler.send_message(chat_id, rbac.deny_message("pricing"))
        return
    parts = cmd.split()
    if len(parts) < 3:
        handler.send_message(
            chat_id,
            "ℹ️ نحوه استفاده:\n/admin_discount «کد» «درصد» [عنوان]\n\n"
            "مثال: /admin_discount welcome 20 تخفیف خوش‌آمد",
        )
        return
    code, percent = parts[1], parts[2]
    title = " ".join(parts[3:]) or f"تخفیف {percent}٪"
    try:
        percent_value = int(percent)
        if not 0 <= percent_value <= 100:
            raise ValueError
    except ValueError:
        handler.send_message(chat_id, "❌ درصد باید عددی بین ۰ تا ۱۰۰ باشد.")
        return
    from apps.subscriptions.models import Discount

    discount, created = Discount.objects.get_or_create(
        code=code.lower(), defaults={"title": title, "percent": percent_value}
    )
    if not created:
        discount.percent = percent_value
        discount.title = title
        discount.is_active = True
        discount.save()
    restrictions.audit(
        admin_id=user_id,
        platform=handler.platform_name,
        action="discount_create",
        target_id=discount.code,
        reason=title,
        detail={"percent": discount.percent, "created": bool(created)},
        notify=True,
    )
    handler.send_message(
        chat_id,
        f"✅ تخفیف «{discount.title}» با کد {discount.code} ({discount.percent}٪) "
        f"{'ساخته شد' if created else 'به‌روزرسانی شد'}.",
    )


def handle_admin_wallet_edit(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_wallet <user_id> <amount> <reason>`` — adjust a balance (critical).

    The reason is mandatory: it lands in the audit log and in the alert the
    owner receives, so an unexplained movement of money is impossible.
    """
    parts = cmd.split()
    if len(parts) < 4:
        handler.send_message(
            chat_id,
            "ℹ️ نحوه استفاده:\n/admin_wallet «شناسه» «مبلغ» «دلیل»\n"
            "مبلغ منفی یعنی کسر از موجودی.\n"
            "مثال: /admin_wallet 123 -5000 جریمه تخلف",
        )
        return
    target, amount = parts[1], parts[2]
    reason = " ".join(parts[3:])
    if not _require(handler, chat_id, user_id, "wallet"):
        return
    try:
        reason = restrictions.require_reason(reason)
    except restrictions.RestrictionError as exc:
        handler.send_message(chat_id, f"❌ {exc}")
        return
    if is_main_admin(user_id, handler.platform_name):
        from apps.wallet.services import WalletError, WalletService

        try:
            txn = WalletService.adjust(
                user_id=target,
                amount=amount,
                description=reason,
                performed_by=user_id,
                platform=handler.platform_name,
            )
        except WalletError as exc:
            handler.send_message(chat_id, f"❌ {exc}")
            return
        kind = restrictions.RestrictionKind.FINE if str(amount).startswith("-") else "manual_adjust"
        restrictions.audit(
            admin_id=user_id,
            platform=handler.platform_name,
            action=kind,
            target_id=target,
            reason=reason,
            detail={"amount": int(amount), "balance_after": txn.balance_after},
        )
        restrictions.notify_owner(
            handler.platform_name,
            admin_name=restrictions.admin_display_name(user_id, handler.platform_name),
            kind=kind,
            target=target,
            reason=reason,
        )
        handler.send_message(
            chat_id,
            f"✅ موجودی {target} به {txn.balance_after:,} رسید.\n📌 دلیل: {reason}",
        )
        return
    _ask_approval(
        handler,
        chat_id,
        action=CriticalAction.WALLET_EDIT,
        requested_by=user_id,
        description=f"تغییر موجودی {target} به میزان {amount} ({reason})",
        payload={"user_id": target, "amount": amount, "description": reason},
    )


def handle_admin_ban(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_ban <user_id> <reason>`` — block a user (reason is mandatory)."""
    _restrict_command(handler, chat_id, user_id, cmd, restrictions.RestrictionKind.BAN)


def handle_admin_restrict(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_restrict <user_id> <reason>`` — strip paid status (mandatory reason)."""
    _restrict_command(handler, chat_id, user_id, cmd, restrictions.RestrictionKind.RESTRICT)


def handle_admin_unban(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_unban <user_id> <reason>`` — lift a ban (still audited)."""
    _restrict_command(handler, chat_id, user_id, cmd, restrictions.RestrictionKind.UNBAN)


def _restrict_command(
    handler: CommandHandler, chat_id: str, user_id: str, cmd: str, kind: str
) -> None:
    """Shared parser for the ban/restrict/unban commands.

    Args:
        handler: Command handler.
        chat_id: Chat to answer in.
        user_id: Admin issuing the command.
        cmd: Raw command text (``/admin_ban 123 reason words``).
        kind: One of :class:`apps.adminpanel.restrictions.RestrictionKind`.

    The ``users`` permission is required first, then the reason, then the
    action itself is applied, audited and reported to the owner.
    """
    parts = cmd.split()
    usage = {
        restrictions.RestrictionKind.BAN: "/admin_ban «شناسه» «دلیل»",
        restrictions.RestrictionKind.RESTRICT: "/admin_restrict «شناسه» «دلیل»",
        restrictions.RestrictionKind.UNBAN: "/admin_unban «شناسه» «دلیل»",
    }[kind]
    if len(parts) < 3:
        handler.send_message(
            chat_id,
            f"ℹ️ نحوه استفاده:\n{usage}\nدلیل اجباری است (عنوان/توضیح محدودیت).",
        )
        return
    target = parts[1]
    reason = " ".join(parts[2:])
    if not _require(handler, chat_id, user_id, "users"):
        return
    try:
        _detail, message = restrictions.apply_restriction(
            platform=handler.platform_name,
            admin_id=user_id,
            target=target,
            kind=kind,
            reason=reason,
        )
    except restrictions.RestrictionError as exc:
        handler.send_message(chat_id, f"❌ {exc}")
        return
    handler.send_message(chat_id, message)


def handle_admin_maintenance(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_maintenance on|off [message]`` — the global kill switch (owner)."""
    if not rbac.can(user_id, "global_settings", platform=handler.platform_name):
        handler.send_message(chat_id, rbac.deny_message("global_settings"))
        return
    from apps.core import bot_settings

    parts = cmd.split(maxsplit=2)
    if len(parts) < 2 or parts[1].lower() not in {"on", "off", "روشن", "خاموش"}:
        handler.send_message(
            chat_id,
            "ℹ️ نحوه استفاده:\n/admin_maintenance on|off [متن پیام]\n\n"
            "متن پیام:\n"
            f"«{bot_settings.maintenance_message()}»",
        )
        return
    enabled = parts[1].lower() in {"on", "روشن"}
    message = parts[2].strip() if len(parts) > 2 else ""
    notice = bot_settings.set_maintenance(enabled=enabled, message=message, updated_by=user_id)
    restrictions.audit(
        admin_id=user_id,
        platform=handler.platform_name,
        action="maintenance_on" if enabled else "maintenance_off",
        target_id="maintenance",
        reason=message or "تغییر وضعیت تعمیرات",
        detail={"enabled": enabled},
        notify=True,
    )
    state = "🔴 ربات متوقف شد" if enabled else "🟢 ربات دوباره فعال شد"
    handler.send_message(chat_id, f"{state}\n📌 پیام: {notice}")


def handle_admin_sales(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_sales on|off`` — open/close the sales window.

    The global sales switch is owner-only. The setting is changed through
    :meth:`apps.adminpanel.domain.AdminService.set_sales`, the same service
    the WebApp sales control calls.
    """
    from apps.core import bot_settings

    from .auth import AdminAuth

    identity = AdminAuth.resolve(user_id=str(user_id), platform=handler.platform_name)
    if not identity.can("sales.manage"):
        handler.send_message(chat_id, "⛔️ کنترل فروش فقط برای مدیر اصلی (مالک) است.")
        return
    parts = cmd.split()
    if len(parts) < 2 or parts[1].lower() not in {"on", "off", "باز", "بسته"}:
        state = "باز ✅" if bot_settings.sales_open() else "بسته ❌"
        handler.send_message(chat_id, f"ℹ️ وضعیت فروش: {state}\nنحوه استفاده: /admin_sales on|off")
        return
    open_ = parts[1].lower() in {"on", "باز"}
    from .domain import AdminService as DomainAdminService

    DomainAdminService.set_sales(actor=identity, open_=open_)
    handler.send_message(
        chat_id,
        (
            "🟢 فروش باز شد — خرید پلن و شارژ فعال است."
            if open_
            else "⏸ فروش بسته شد — خرید پلن و شارژ متوقف است."
        ),
    )


def handle_admin_perm_toggle(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_perm_toggle <user_id> <permission>`` — flip one admin permission."""
    if not rbac.can(user_id, "manage_admins", platform=handler.platform_name):
        handler.send_message(chat_id, rbac.deny_message("manage_admins"))
        return
    from apps.core.permissions import ALL_PERMISSIONS

    from .auth import ADMIN_PERMISSIONS, OWNER_ONLY_ACTIONS, AuthorizationError

    parts = cmd.split()
    if len(parts) < 3:
        handler.send_message(
            chat_id,
            "ℹ️ نحوه استفاده:\n/admin_perm_toggle «شناسه» «دسترسی»\n\n"
            f"دسترسی‌های مجاز: {', '.join(ALL_PERMISSIONS)}\n"
            f"دسترسی‌های تفکیکی: {', '.join(ADMIN_PERMISSIONS)}",
        )
        return
    target, permission = parts[1], parts[2].strip().lower()
    if permission in OWNER_ONLY_ACTIONS:
        handler.send_message(chat_id, f"❌ دسترسی «{permission}» فقط برای مالک است.")
        return
    if permission not in set(ALL_PERMISSIONS) | set(ADMIN_PERMISSIONS):
        handler.send_message(chat_id, f"❌ دسترسی نامعتبر است: {permission}")
        return
    record = AdminService.get(target, handler.platform_name)
    if record is None:
        handler.send_message(chat_id, "❌ مدیر پیدا نشد.")
        return
    if record.is_main:
        handler.send_message(chat_id, "❌ دسترسی مدیر اصلی قابل تغییر نیست.")
        return
    current = list(record.permissions or [])
    if permission in current:
        current = [p for p in current if p != permission]
        changed_to = "غیرفعال شد"
    else:
        current = sorted(set(current) | {permission})
        changed_to = "فعال شد"
    from .auth import AdminAuth
    from .domain import AdminService as DomainAdminService

    identity = AdminAuth.resolve(user_id=str(user_id), platform=handler.platform_name)
    try:
        DomainAdminService.set_admin_permissions(
            actor=identity,
            user_id=target,
            permissions=current,
            reason="تغییر تکی دسترسی مدیر",
        )
    except (AdminError, AuthorizationError) as exc:
        handler.send_message(chat_id, f"❌ {exc}")
        return
    handler.send_message(chat_id, f"✅ دسترسی «{permission}» برای {target}: {changed_to}")


def handle_admin_delete_user(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_delete_user <user_id>`` — delete a user's data (owner only)."""
    if not rbac.can(user_id, "delete_user", platform=handler.platform_name):
        handler.send_message(chat_id, rbac.deny_message("delete_user"))
        return
    parts = cmd.split()
    if len(parts) < 2:
        handler.send_message(chat_id, "ℹ️ نحوه استفاده: /admin_delete_user «شناسه»")
        return
    target = parts[1]
    if not _require(handler, chat_id, user_id, "users"):
        return
    from apps.payments.models import Payment
    from apps.subscriptions.models import Subscription
    from apps.wallet.models import Wallet

    counts = {
        "wallet": Wallet.objects.filter(user_id=target, platform=handler.platform_name).delete()[0],
        "payments": Payment.objects.filter(user_id=target, platform=handler.platform_name).delete()[
            0
        ],
        "subscription": Subscription.objects.filter(
            user_id=target, platform=handler.platform_name
        ).delete()[0],
    }
    restrictions.audit(
        admin_id=user_id,
        platform=handler.platform_name,
        action="user_deleted",
        target_id=target,
        reason="حذف داده‌های کاربر",
        detail=counts,
        notify=True,
    )
    handler.send_message(chat_id, f"✅ اطلاعات {target} حذف شد: {counts}")


def handle_admin_approvals(handler: CommandHandler, chat_id: str, user_id: str, _cmd: str) -> None:
    """``/admin_approvals`` — list pending approval requests (main admin)."""
    if not is_main_admin(user_id, handler.platform_name):
        _deny(handler, chat_id)
        return
    pending = AdminService.pending_approvals()
    if not pending:
        handler.send_message(chat_id, "✅ هیچ درخواست در انتظار تاییدی وجود ندارد.")
        return
    lines = ["🔐 درخواست‌های در انتظار تایید:", ""]
    for item in pending:
        lines.append(f"#{item.pk} — {item.get_action_display()} — {item.description}")
    handler.send_message(chat_id, "\n".join(lines))


def handle_admin_grant(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_grant <user_id> [plan_code]`` — grant a subscription."""
    from apps.subscriptions.services import SubscriptionError, SubscriptionService

    parts = cmd.split()
    if len(parts) < 2:
        handler.send_message(
            chat_id,
            "ℹ️ نحوه استفاده:\n/admin_grant «شناسه» [کد پلن]\n\n" "مثال: /admin_grant 123456 pro",
        )
        return
    target = parts[1]
    plan_code = parts[2] if len(parts) > 2 else ""
    if not _require(handler, chat_id, user_id, "subscription"):
        return
    if is_main_admin(user_id, handler.platform_name):
        try:
            if plan_code:
                plan = SubscriptionService.get_plan(plan_code)
                if plan is None:
                    handler.send_message(chat_id, "❌ پلن پیدا نشد.")
                    return
                subscription = SubscriptionService.activate(
                    user_id=target,
                    plan=plan,
                    platform=handler.platform_name,
                    source="admin",
                )
            else:
                subscription = SubscriptionService.grant_free(
                    user_id=target, platform=handler.platform_name
                )
        except SubscriptionError as exc:
            handler.send_message(chat_id, f"❌ {exc}")
            return
        restrictions.audit(
            admin_id=user_id,
            platform=handler.platform_name,
            action="subscription_granted",
            target_id=target,
            reason="اعطای دستی اشتراک",
            detail={
                "plan": subscription.plan.code if subscription.plan else "",
                "expires_at": (
                    subscription.expires_at.isoformat() if subscription.expires_at else ""
                ),
            },
            notify=True,
        )
        handler.send_message(
            chat_id,
            f"✅ اشتراک {target} فعال شد "
            f"({subscription.plan.title if subscription.plan else '—'}).",
        )
        return
    _ask_approval(
        handler,
        chat_id,
        action=CriticalAction.TOGGLE_SUBSCRIPTION,
        requested_by=user_id,
        description=f"اعطای اشتراک به {target}",
        payload={"user_id": target, "plan_code": plan_code, "grant": True},
    )


def _userinfo() -> object:
    """Import the user-info commands lazily (they import this module's guards)."""
    from . import userinfo

    return userinfo


def _open_admin_panel(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/apanel`` — open the operational Admin panel (any authorized Admin)."""
    del cmd
    from . import admin_panel
    from .auth import AdminAuth

    identity = AdminAuth.resolve(user_id=str(user_id), platform=handler.platform_name)
    if not identity.is_staff:
        from .guards import deny

        deny(handler, chat_id)
        return
    admin_panel.open_panel(platform=handler.platform_name, chat_id=chat_id, user_id=user_id)


#: command name -> handler
ADMIN_COMMANDS = {
    "/admin": handle_admin,
    "/admin_add": handle_admin_add,
    "/admin_remove": handle_admin_remove,
    "/admin_perms": handle_admin_perms,
    "/admin_toggle_subscription": handle_admin_toggle_subscription,
    "/admin_broadcast": handle_admin_broadcast,
    "/admin_ban": handle_admin_ban,
    "/admin_unban": handle_admin_unban,
    "/admin_restrict": handle_admin_restrict,
    "/admin_maintenance": handle_admin_maintenance,
    "/admin_sales": handle_admin_sales,
    "/admin_perm_toggle": handle_admin_perm_toggle,
    "/admin_plan_create": handle_admin_plan_create,
    "/admin_plan_edit": handle_admin_plan_edit,
    "/admin_plan_delete": handle_admin_plan_delete,
    "/admin_discount": handle_admin_discount,
    "/admin_wallet": handle_admin_wallet_edit,
    "/admin_delete_user": handle_admin_delete_user,
    "/admin_approvals": handle_admin_approvals,
    "/admin_grant": handle_admin_grant,
    # The operational Admin panel (inline buttons, every authorized Admin).
    "/apanel": _open_admin_panel,
    # User lookup and statistics (apps.adminpanel.userinfo).
    "/admin_user_info": _userinfo().handle_admin_user_info,
    "/admin_stats": _userinfo().handle_admin_stats,
    "/admin_user_list": _userinfo().handle_admin_user_list,
    "/admin_search": _userinfo().handle_admin_search,
    "/setup_webapp": _userinfo().handle_setup_webapp,
}

# The owner's system-error diagnostics — registered only while the error
# monitor is on (re-enable: FEATURE_ERROR_MONITOR=true).
if FEATURE_FLAGS["ERROR_MONITOR"]:
    from apps.core.errors import handle_health_errors

    ADMIN_COMMANDS["/health_errors"] = handle_health_errors
