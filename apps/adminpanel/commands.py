"""Admin command handlers.

They receive the command text and reply through the platform handler, keeping
the command layer in ``apps/bridge`` thin.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from apps.core.permissions import is_main_admin, main_admin_id

from .keyboards import admin_keyboard, admin_menu_text, approval_buttons
from .models import CriticalAction
from .services import AdminError, AdminService

if TYPE_CHECKING:  # pragma: no cover - typing only
    from apps.bridge.commands import CommandHandler

logger = logging.getLogger(__name__)

DENIED = "⛔️ شما دسترسی لازم برای این عملیات را ندارید.\nاین بخش فقط برای مدیران فعال است."


def _deny(handler: CommandHandler, chat_id: str) -> None:
    handler.send_message(chat_id, DENIED)


def _require(handler: CommandHandler, chat_id: str, user_id: str, perm: str) -> bool:
    """Send a denial message and return ``False`` when the permission is missing."""
    if AdminService.has_permission(user_id, perm, platform=handler.platform_name):
        return True
    _deny(handler, chat_id)
    return False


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
            str(main_admin_id()), text, approval_buttons(approval.pk)
        )
    except Exception:  # pragma: no cover - network errors must not crash the bot
        logger.exception("Could not send approval request")
        handler.send_message(chat_id, "⚠️ ارسال درخواست تایید به مدیر اصلی ممکن نشد.")
    handler.send_message(chat_id, "📨 درخواست شما برای مدیر اصلی ارسال شد و در انتظار تایید است.")


def handle_admin(handler: CommandHandler, chat_id: str, user_id: str, _cmd: str) -> None:
    """``/admin`` — open the admin panel with the caller's keyboard."""
    from .services import AdminService

    if not AdminService.is_admin(user_id, platform=handler.platform_name):
        _deny(handler, chat_id)
        return
    record = AdminService.get(user_id, platform=handler.platform_name)
    # The main admin always sees the full menu (``None`` = no restriction).
    permissions = None if record is None or record.is_main else list(record.permissions or [])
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
    section = ADMIN_SECTIONS.get(key)
    if section is None:
        return True
    handler.send_message(chat_id, section(chat_id, user_id, key))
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
    lines.append("افزودن مدیر: /admin_add <شناسه> <دسترسی‌ها>")
    return "\n".join(lines)


def _section_discounts(_chat_id: str, _user_id: str, _key: str) -> str:
    from apps.subscriptions.models import Discount

    rows = Discount.objects.all()[:20]
    if not rows:
        return "🎁 تخفیفی ثبت نشده است. ساخت: /admin_discount <کد> <درصد>"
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
        "• واریز به کاربر: /deposit <شناسه> <مبلغ>\n"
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
        "• اطلاعات کاربر: /admin_user_info <شناسه>"
    )


def _section_subscriptions(_chat_id: str, _user_id: str, _key: str) -> str:
    from apps.subscriptions.services import SubscriptionService

    return "⭐ بخش اشتراک\n\n" + (
        f"فعال: {SubscriptionService.stats()['active']}\n"
        "• تغییر وضعیت: /admin_toggle_subscription <شناسه>"
    )


def _section_broadcast(_chat_id: str, _user_id: str, _key: str) -> str:
    return "📣 بخش پیام\n\nارسال پیام همگانی: /admin_broadcast <متن>"


def _section_settings(chat_id: str, _user_id: str, _key: str) -> str:
    from apps.core.feature_status import status_lines

    return "⚙️ تنظیمات و وضعیت سرویس‌ها\n\n" + "\n".join(status_lines())


ADMIN_SECTIONS = {
    "stats": _section_stats,
    "users": _section_users,
    "wallet": _section_wallet,
    "subscription": _section_subscriptions,
    "discount": _section_discounts,
    "plans": _section_plans,
    "admins": _section_admins,
    "broadcast": _section_broadcast,
    "settings": _section_settings,
}


# ---------------------------------------------------------------------------
# Critical actions — executed directly by the main admin, queued for sub-admins
# ---------------------------------------------------------------------------


def handle_admin_add(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_add <user_id> [permissions]`` — add a sub-admin."""
    parts = cmd.split()
    if len(parts) < 2:
        handler.send_message(
            chat_id,
            "ℹ️ نحوه استفاده:\n/admin_add <شناسه> [دسترسی‌ها]\n\n"
            "مثال: /admin_add 123456 stats,wallet",
        )
        return
    target = parts[1]
    perms = parts[2] if len(parts) > 2 else ""
    if is_main_admin(user_id):
        try:
            admin = AdminService.add_sub_admin(
                user_id=target,
                added_by=user_id,
                permissions=perms,
                platform=handler.platform_name,
            )
        except AdminError as exc:
            handler.send_message(chat_id, f"❌ {exc}")
            return
        handler.send_message(
            chat_id,
            f"✅ مدیر {admin.user_id} اضافه شد.\n"
            f"دسترسی‌ها: {', '.join(admin.permissions) or 'هیچ'}",
        )
        return
    if not _require(handler, chat_id, user_id, "admins"):
        return
    _ask_approval(
        handler,
        chat_id,
        action=CriticalAction.ADMIN_ADD,
        requested_by=user_id,
        description=f"افزودن مدیر {target} با دسترسی {perms or 'هیچ'}",
        payload={"user_id": target, "permissions": perms},
    )


def handle_admin_remove(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_remove <user_id>`` — remove a sub-admin."""
    parts = cmd.split()
    if len(parts) < 2:
        handler.send_message(chat_id, "ℹ️ نحوه استفاده: /admin_remove <شناسه>")
        return
    target = parts[1]
    try:
        if is_main_admin(user_id):
            ok = AdminService.remove_admin(user_id=target, platform=handler.platform_name)
            handler.send_message(
                chat_id,
                f"✅ مدیر {target} حذف شد." if ok else f"مدیر {target} پیدا نشد.",
            )
            return
        if not _require(handler, chat_id, user_id, "admins"):
            return
        _ask_approval(
            handler,
            chat_id,
            action=CriticalAction.ADMIN_REMOVE,
            requested_by=user_id,
            description=f"حذف مدیر {target}",
            payload={"user_id": target},
        )
    except AdminError as exc:
        handler.send_message(chat_id, f"❌ {exc}")


def handle_admin_perms(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_perms <user_id> <permissions>`` — change a sub-admin's access."""
    parts = cmd.split()
    if len(parts) < 3:
        handler.send_message(
            chat_id,
            "ℹ️ نحوه استفاده:\n/admin_perms <شناسه> <دسترسی‌ها>\n\n"
            "مثال: /admin_perms 123456 stats,wallet\n"
            "برای حذف همه دسترسی‌ها: /admin_perms 123456 -",
        )
        return
    target = parts[1]
    perms = " ".join(parts[2:])
    if perms.strip() == "-":
        perms = ""
    try:
        if is_main_admin(user_id):
            new_perms = AdminService.set_permissions(
                user_id=target, permissions=perms, platform=handler.platform_name
            )
            handler.send_message(
                chat_id, f"✅ دسترسی‌های {target}: {', '.join(new_perms) or 'هیچ'}"
            )
            return
        if not _require(handler, chat_id, user_id, "admins"):
            return
        _ask_approval(
            handler,
            chat_id,
            action=CriticalAction.ADMIN_PERMS,
            requested_by=user_id,
            description=f"تغییر دسترسی {target} به {perms or 'هیچ'}",
            payload={"user_id": target, "permissions": perms},
        )
    except AdminError as exc:
        handler.send_message(chat_id, f"❌ {exc}")


def handle_admin_toggle_subscription(
    handler: CommandHandler, chat_id: str, user_id: str, cmd: str
) -> None:
    """``/admin_toggle_subscription <user_id>`` — activate/deactivate a subscription."""
    parts = cmd.split()
    if len(parts) < 2:
        handler.send_message(chat_id, "ℹ️ نحوه استفاده: /admin_toggle_subscription <شناسه>")
        return
    target = parts[1]
    if not _require(handler, chat_id, user_id, "subscription"):
        return
    if is_main_admin(user_id):
        from apps.subscriptions.services import SubscriptionService

        state = SubscriptionService.toggle(user_id=target, platform=handler.platform_name)
        if state is None:
            handler.send_message(chat_id, f"کاربر {target} اشتراکی ندارد.")
        else:
            handler.send_message(
                chat_id, f"✅ اشتراک {target} {'فعال' if state else 'غیرفعال'} شد."
            )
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
    from apps.payments.models import Payment
    from apps.subscriptions.models import Subscription
    from apps.wallet.models import Wallet

    text = cmd.split(maxsplit=1)[1].strip() if len(cmd.split(maxsplit=1)) > 1 else ""
    if not text:
        handler.send_message(chat_id, "ℹ️ نحوه استفاده: /admin_broadcast <متن پیام>")
        return
    if not _require(handler, chat_id, user_id, "broadcast"):
        return
    recipients = set(Wallet.objects.values_list("user_id", flat=True)) | set(
        Subscription.objects.values_list("user_id", flat=True)
    )
    recipients |= set(Payment.objects.values_list("user_id", flat=True))
    recipients.discard(str(user_id))
    from apps.platforms.registry import get_connector

    sent = failed = 0
    try:
        connector = get_connector(handler.platform_name)
    except Exception:
        handler.send_message(chat_id, "❌ اتصال به پیام‌رسان برقرار نشد.")
        return
    for recipient in recipients:
        try:
            connector.send_message(recipient, f"📣 {text}")
            sent += 1
        except Exception:
            failed += 1
    handler.send_message(chat_id, f"📣 پیام ارسال شد.\nموفق: {sent}\nناموفق: {failed}")


def handle_admin_plan_create(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_plan_create <code> <title> <price> <days>`` — create a plan."""
    parts = cmd.split()
    if len(parts) < 5:
        handler.send_message(
            chat_id,
            "ℹ️ نحوه استفاده:\n/admin_plan_create <کد> <عنوان> <قیمت> <روز>\n\n"
            "مثال: /admin_plan_create semester نیم‌سال 200000 180",
        )
        return
    code, title, price, days = parts[1], parts[2], parts[3], parts[4]
    if not _require(handler, chat_id, user_id, "plans"):
        return
    try:
        int(price)
        int(days)
    except ValueError:
        handler.send_message(chat_id, "❌ قیمت و مدت باید عدد باشند.")
        return
    if is_main_admin(user_id):
        from apps.subscriptions.services import SubscriptionError, SubscriptionService

        try:
            plan = SubscriptionService.create_plan(
                code=code, title=title, price=int(price), duration_days=int(days)
            )
        except SubscriptionError as exc:
            handler.send_message(chat_id, f"❌ {exc}")
            return
        handler.send_message(chat_id, f"✅ پلن «{plan.title}» ساخته شد (کد: {plan.code}).")
        return
    _ask_approval(
        handler,
        chat_id,
        action=CriticalAction.PLAN_CREATE,
        requested_by=user_id,
        description=f"ساخت پلن {title} با قیمت {price} برای {days} روز",
        payload={
            "code": code,
            "title": title,
            "price": int(price),
            "duration_days": int(days),
        },
    )


def handle_admin_plan_edit(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_plan_edit <code> <field=value> ...`` — edit a plan."""
    parts = cmd.split()
    if len(parts) < 3:
        handler.send_message(
            chat_id,
            "ℹ️ نحوه استفاده:\n/admin_plan_edit <کد> <فیلد=مقدار> ...\n\n"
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
    if not _require(handler, chat_id, user_id, "plans"):
        return
    if is_main_admin(user_id):
        from apps.subscriptions.services import SubscriptionService

        plan = SubscriptionService.get_plan(code)
        if plan is None:
            handler.send_message(chat_id, "❌ پلن پیدا نشد.")
            return
        for key, value in payload.items():
            setattr(plan, key, value)
        plan.full_clean(exclude=["code"])
        plan.save()
        handler.send_message(chat_id, f"✅ پلن «{plan.title}» به‌روزرسانی شد.")
        return
    _ask_approval(
        handler,
        chat_id,
        action=CriticalAction.PLAN_EDIT,
        requested_by=user_id,
        description=f"ویرایش پلن {code}: {payload}",
        payload={"code": code, **payload},
    )


def handle_admin_plan_delete(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_plan_delete <code>`` — delete a plan."""
    parts = cmd.split()
    if len(parts) < 2:
        handler.send_message(chat_id, "ℹ️ نحوه استفاده: /admin_plan_delete <کد>")
        return
    code = parts[1]
    if not _require(handler, chat_id, user_id, "plans"):
        return
    if is_main_admin(user_id):
        from apps.subscriptions.models import Plan

        plan = Plan.objects.filter(code=code).first()
        if plan is None:
            handler.send_message(chat_id, "❌ پلن پیدا نشد.")
        elif plan.subscriptions.exists():
            handler.send_message(chat_id, "❌ این پلن برای کاربران فعال است و حذف نمی‌شود.")
        else:
            plan.delete()
            handler.send_message(chat_id, f"✅ پلن {code} حذف شد.")
        return
    _ask_approval(
        handler,
        chat_id,
        action=CriticalAction.PLAN_DELETE,
        requested_by=user_id,
        description=f"حذف پلن {code}",
        payload={"code": code},
    )


def handle_admin_discount(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_discount <code> <percent> [title]`` — create a discount code."""
    parts = cmd.split()
    if len(parts) < 3:
        handler.send_message(
            chat_id,
            "ℹ️ نحوه استفاده:\n/admin_discount <کد> <درصد> [عنوان]\n\n"
            "مثال: /admin_discount welcome 20 تخفیف خوش‌آمد",
        )
        return
    code, percent = parts[1], parts[2]
    title = " ".join(parts[3:]) or f"تخفیف {percent}٪"
    if not _require(handler, chat_id, user_id, "discount"):
        return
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
    handler.send_message(
        chat_id,
        f"✅ تخفیف «{discount.title}» با کد {discount.code} ({discount.percent}٪) "
        f"{'ساخته شد' if created else 'به‌روزرسانی شد'}.",
    )


def handle_admin_user_info(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_user_info <user_id>`` — show everything known about a user."""
    parts = cmd.split()
    if len(parts) < 2:
        handler.send_message(chat_id, "ℹ️ نحوه استفاده: /admin_user_info <شناسه>")
        return
    target = parts[1]
    if not _require(handler, chat_id, user_id, "users"):
        return
    from apps.payments.models import Payment
    from apps.subscriptions.models import Subscription
    from apps.wallet.services import WalletService

    balance = WalletService.balance_of(user_id=target)
    sub = Subscription.objects.filter(user_id=target).first()
    payments = Payment.objects.filter(user_id=target).count()
    lines = [
        f"👤 کاربر {target}",
        "",
        f"👛 موجودی: {balance:,} ریال",
        f"⭐ اشتراک: {sub.plan.title if sub and sub.plan else 'ندارد'}"
        f"{' (فعال)' if sub and sub.is_valid else ''}",
        f"🧾 تعداد پرداخت‌ها: {payments}",
    ]
    if AdminService.is_admin(target, platform=handler.platform_name):
        lines.append("🛡 این کاربر مدیر است.")
    handler.send_message(chat_id, "\n".join(lines))


def handle_admin_wallet_edit(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_wallet <user_id> <amount>`` — adjust a balance (critical)."""
    parts = cmd.split()
    if len(parts) < 3:
        handler.send_message(
            chat_id,
            "ℹ️ نحوه استفاده:\n/admin_wallet <شناسه> <مبلغ>\n" "مبلغ منفی یعنی کسر از موجودی.",
        )
        return
    target, amount = parts[1], parts[2]
    if not _require(handler, chat_id, user_id, "wallet"):
        return
    if is_main_admin(user_id):
        from apps.wallet.services import WalletError, WalletService

        try:
            txn = WalletService.adjust(user_id=target, amount=amount, performed_by=user_id)
        except WalletError as exc:
            handler.send_message(chat_id, f"❌ {exc}")
            return
        handler.send_message(chat_id, f"✅ موجودی {target} به {txn.balance_after:,} رسید.")
        return
    _ask_approval(
        handler,
        chat_id,
        action=CriticalAction.WALLET_EDIT,
        requested_by=user_id,
        description=f"تغییر موجودی {target} به میزان {amount}",
        payload={"user_id": target, "amount": amount},
    )


def handle_admin_delete_user(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_delete_user <user_id>`` — delete a user's data (critical)."""
    parts = cmd.split()
    if len(parts) < 2:
        handler.send_message(chat_id, "ℹ️ نحوه استفاده: /admin_delete_user <شناسه>")
        return
    target = parts[1]
    if not _require(handler, chat_id, user_id, "users"):
        return
    if is_main_admin(user_id):
        from apps.payments.models import Payment
        from apps.subscriptions.models import Subscription
        from apps.wallet.models import Wallet

        counts = {
            "wallet": Wallet.objects.filter(user_id=target).delete()[0],
            "payments": Payment.objects.filter(user_id=target).delete()[0],
            "subscription": Subscription.objects.filter(user_id=target).delete()[0],
        }
        handler.send_message(chat_id, f"✅ اطلاعات {target} حذف شد: {counts}")
        return
    _ask_approval(
        handler,
        chat_id,
        action=CriticalAction.DELETE_USER,
        requested_by=user_id,
        description=f"حذف کامل اطلاعات کاربر {target}",
        payload={"user_id": target},
    )


def handle_admin_approvals(handler: CommandHandler, chat_id: str, user_id: str, _cmd: str) -> None:
    """``/admin_approvals`` — list pending approval requests (main admin)."""
    if not is_main_admin(user_id):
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
            "ℹ️ نحوه استفاده:\n/admin_grant <شناسه> [کد پلن]\n\n" "مثال: /admin_grant 123456 pro",
        )
        return
    target = parts[1]
    plan_code = parts[2] if len(parts) > 2 else ""
    if not _require(handler, chat_id, user_id, "subscription"):
        return
    if is_main_admin(user_id):
        try:
            if plan_code:
                plan = SubscriptionService.get_plan(plan_code)
                if plan is None:
                    handler.send_message(chat_id, "❌ پلن پیدا نشد.")
                    return
                subscription = SubscriptionService.activate(
                    user_id=target, plan=plan, source="admin"
                )
            else:
                subscription = SubscriptionService.grant_free(user_id=target)
        except SubscriptionError as exc:
            handler.send_message(chat_id, f"❌ {exc}")
            return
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
        payload={"user_id": target, "plan_code": plan_code},
    )


#: command name -> handler
ADMIN_COMMANDS = {
    "/admin": handle_admin,
    "/admin_add": handle_admin_add,
    "/admin_remove": handle_admin_remove,
    "/admin_perms": handle_admin_perms,
    "/admin_toggle_subscription": handle_admin_toggle_subscription,
    "/admin_broadcast": handle_admin_broadcast,
    "/admin_plan_create": handle_admin_plan_create,
    "/admin_plan_edit": handle_admin_plan_edit,
    "/admin_plan_delete": handle_admin_plan_delete,
    "/admin_discount": handle_admin_discount,
    "/admin_user_info": handle_admin_user_info,
    "/admin_wallet": handle_admin_wallet_edit,
    "/admin_delete_user": handle_admin_delete_user,
    "/admin_approvals": handle_admin_approvals,
    "/admin_grant": handle_admin_grant,
}
