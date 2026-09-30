"""Admin commands for looking up users and overall statistics.

Split out of :mod:`apps.adminpanel.commands` to keep that module at a
readable size. Every handler follows the same shape as the rest of the admin
commands: ``(handler, chat_id, user_id, cmd) -> None`` and admin-gated.
"""

from __future__ import annotations

import logging
import os
from datetime import timedelta
from typing import TYPE_CHECKING

from django.db.models import Q, Sum
from django.utils import timezone

if TYPE_CHECKING:  # pragma: no cover - typing only
    from apps.bridge.commands import CommandHandler

from apps.adminpanel.guards import DENIED
from apps.adminpanel.guards import require as _require
from apps.users.models import UserProfile

logger = logging.getLogger(__name__)

#: Page size for ``/admin_user_list``.
PAGE_SIZE = 10

#: Public HTTPS origin of this deployment; nip.io gives a real certificate
#: without buying a domain.
WEBAPP_BASE = os.getenv("WEBAPP_BASE_URL", "https://198-105-112-24.nip.io").rstrip("/")

USAGE_HINT = (
    "ℹ️ نحوه استفاده:\n"
    "• /admin_user_info «شناسه یا @یوزرنیم»\n"
    "• /admin_user_list\n"
    "• /admin_search «جستجو»\n"
    "• /admin_stats\n"
    "• /setup_webapp"
)


def _resolve(query: str) -> UserProfile | None:
    """Find one user by numeric id or @username.

    Args:
        query: A user id, or a username with or without a leading ``@``.

    Returns:
        The matching :class:`UserProfile`, or ``None``.
    """
    q = query.strip()
    if not q:
        return None
    if q.lstrip("@").isdigit():
        return UserProfile.objects.filter(user_id=q.lstrip("@")).first()
    return UserProfile.objects.filter(username__iexact=q.lstrip("@")).first()


def _money(value) -> str:
    """Format an amount in thousands separators.

    Args:
        value: Numeric amount, possibly ``None``.

    Returns:
        The formatted amount.
    """
    return f"{int(value or 0):,}"


def handle_setup_webapp(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/setup_webapp`` — publish the Mini App as the chat menu button."""
    del cmd
    from apps.core.permissions import is_main_admin

    if not is_main_admin(user_id, handler.platform_name):
        handler.send_message(chat_id, DENIED)
        return

    url = f"{WEBAPP_BASE}/webapp/"
    connector = handler.connector
    try:
        connector.set_chat_menu_button(url, text="🚀 Mini App")
    except Exception as exc:  # network / API rejection
        logger.exception("setChatMenuButton failed")
        handler.send_message(chat_id, f"❌ ثبت دکمه منو ناموفق بود:\n<code>{_esc(exc)}</code>")
        return
    handler.send_message(
        chat_id,
        "✅ دکمه «🚀 Mini App» ثبت شد.\n"
        f"آدرس: {url}\n\n"
        "کاربران اکنون می‌توانند از منوی چت، مینی‌اپ را باز کنند.",
    )


def _esc(text) -> str:
    """Escape a value for Telegram's HTML parse mode.

    Args:
        text: Raw value.

    Returns:
        HTML-escaped text.
    """
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _has_activity(user_id: str) -> bool:
    """Whether a user id appears anywhere, even without a stored profile.

    Args:
        user_id: Platform user id.

    Returns:
        ``True`` when the user has a wallet, subscription, payment or message.
    """
    from apps.chat.models import ChatMessage
    from apps.payments.models import PaymentRequest
    from apps.subscriptions.models import Subscription
    from apps.wallet.models import Wallet

    return (
        Wallet.objects.filter(user_id=user_id).exists()
        or Subscription.objects.filter(user_id=user_id).exists()
        or PaymentRequest.objects.filter(user_id=user_id).exists()
        or ChatMessage.objects.filter(platform_user_id=user_id).exists()
    )


def _blank_profile(user_id: str, platform: str) -> UserProfile:
    """Build an unsaved profile so an id-only user renders with the same layout.

    Args:
        user_id: Platform user id.
        platform: Platform the admin is operating on, so wallet and
            subscription lookups hit the same rows the rest of the bot writes.

    Returns:
        An in-memory :class:`UserProfile` with empty name fields.
    """
    return UserProfile(platform=platform, user_id=str(user_id))


def handle_admin_user_info(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_user_info <id|@username>`` — full profile of one user."""
    parts = cmd.split()
    if len(parts) < 2:
        handler.send_message(chat_id, USAGE_HINT)
        return
    if not _require(handler, chat_id, user_id, "users"):
        return

    from apps.bridge.webapp_views import _user_facts

    target = parts[1]
    profile = _resolve(target)
    if profile is None:
        # No profile: a user who only ever had a wallet/subscription/payment
        # (created before profiles were recorded) is still worth inspecting.
        known_id = target.lstrip("@") if target.lstrip("@").isdigit() else None
        if not known_id or not _has_activity(known_id):
            handler.send_message(
                chat_id,
                f"❌ کاربری با «{_esc(target)}» پیدا نشد.\n"
                "فقط کاربرانی که حداقل یک پیام داده‌اند ثبت شده‌اند.",
            )
            return
        profile = _blank_profile(known_id, handler.platform_name)

    f = _user_facts(profile.user_id, profile.platform)
    status = "🚫 مسدود" if profile.is_banned else "✅ فعال"
    lines = [
        "👤 اطلاعات کاربر",
        "━━━━━━━━━━━━━━━━━",
        f"🆔 ID: <code>{_esc(profile.user_id)}</code>",
        f"👤 نام: {_esc(f['name'] or '—')}",
        f"🔗 یوزرنیم: {'@' + _esc(f['username']) if f['username'] else '—'}",
        f"📅 عضویت: {f['first_seen_at'][:10] if f['first_seen_at'] else '—'}",
        f"📊 تعداد پیام‌ها: {f['message_count']:,}",
        f"💎 اشتراک فعلی: {_esc(f['subscription'] or 'ندارد')}",
        f"📅 انقضا: {f['expires_at'][:10] if f['expires_at'] else '—'}",
        f"💰 موجودی: {_money(f['balance'])} ریال",
        f"🛒 تعداد خرید: {f['purchase_count']:,}",
        f"💵 مجموع پرداختی: {_money(f['total_paid'])} ریال",
        f"📄 فایل‌های پردازش‌شده: {f['file_count']:,}",
        f"🚫 وضعیت: {status}",
    ]
    handler.send_message(chat_id, "\n".join(lines))


def handle_admin_stats(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_stats`` — headline numbers for the bot."""
    del cmd
    if not _require(handler, chat_id, user_id, "stats"):
        return

    from apps.chat.models import ChatMessage
    from apps.files.models import UploadedFile
    from apps.payments.models import PaymentRequest, PaymentRequestStatus
    from apps.subscriptions.models import Subscription

    now = timezone.now()
    total_users = UserProfile.objects.count()
    active_24h = UserProfile.objects.filter(last_seen_at__gte=now - timedelta(hours=24)).count()
    week_ago = now - timedelta(days=7)
    prev_week = now - timedelta(days=14)
    new_week = UserProfile.objects.filter(first_seen_at__gte=week_ago).count()
    old_week = UserProfile.objects.filter(
        first_seen_at__gte=prev_week, first_seen_at__lt=week_ago
    ).count()
    growth = ((new_week - old_week) / old_week * 100) if old_week else (100.0 if new_week else 0.0)

    approved = PaymentRequest.objects.filter(status=PaymentRequestStatus.APPROVED)
    lines = [
        "📊 آمار ربات",
        "━━━━━━━━━━━━━━━━━",
        f"👥 کل کاربران: {total_users:,}",
        f"✅ فعال (۲۴ ساعت): {active_24h:,}",
        f"💎 اشتراک فعال: {Subscription.objects.filter(is_active=True).count():,}",
        f"💰 درآمد کل: {_money(approved.aggregate(s=Sum('amount'))['s'])} ریال",
        f"📄 فایل‌های پردازش‌شده: {UploadedFile.objects.count():,}",
        f"📩 پیام‌ها: {ChatMessage.objects.count():,}",
        f"📈 رشد هفتگی: {growth:+.1f}٪",
    ]
    handler.send_message(chat_id, "\n".join(lines))


def _user_list_page(page: int) -> tuple[str, int]:
    """Render one page of the user list.

    Args:
        page: 1-based page number.

    Returns:
        ``(text, total_pages)``.
    """
    qs = UserProfile.objects.all()
    total = qs.count()
    total_pages = max(1, -(-total // PAGE_SIZE))
    page = max(1, min(page, total_pages))
    rows = qs[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
    if not rows:
        return "📭 هیچ کاربری ثبت نشده است.", total_pages

    from apps.subscriptions.models import Subscription

    subs = {
        s.user_id: s
        for s in Subscription.objects.filter(user_id__in=[r.user_id for r in rows]).select_related(
            "plan"
        )
    }
    lines = [f"👥 کاربران — صفحه {page} از {total_pages}", "━━━━━━━━━━━━━━━━━"]
    for r in rows:
        sub = subs.get(r.user_id)
        name = _esc(r.display_name)[:24]
        plan = _esc(sub.plan.title) if sub and sub.plan else "—"
        lines.append(f"{r.user_id} | {name} | {plan} | {r.first_seen_at:%Y-%m-%d}")
    return "\n".join(lines), total_pages


def handle_admin_user_list(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_user_list [page]`` — paginated user list."""
    if not _require(handler, chat_id, user_id, "users"):
        return
    parts = cmd.split()
    page = 1
    if len(parts) > 1 and parts[1].isdigit():
        page = int(parts[1])

    text, total_pages = _user_list_page(page)
    buttons = []
    if page > 1:
        buttons.append(("⬅️ قبلی", f"adm:users:{page - 1}"))
    if page < total_pages:
        buttons.append(("➡️ بعدی", f"adm:users:{page + 1}"))
    if buttons:
        handler.send_screen(
            chat_id, text, screen="admin_users", markup={"inline_keyboard": [buttons]}
        )
    else:
        handler.send_message(chat_id, text)


def handle_admin_search(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_search <query>`` — find users by name, @username or id."""
    parts = cmd.split(None, 1)
    if len(parts) < 2 or not parts[1].strip():
        handler.send_message(chat_id, USAGE_HINT)
        return
    if not _require(handler, chat_id, user_id, "users"):
        return

    q = parts[1].strip().lstrip("@")
    matches = list(
        UserProfile.objects.filter(
            Q(user_id__icontains=q)
            | Q(username__icontains=q)
            | Q(first_name__icontains=q)
            | Q(last_name__icontains=q)
        )[:20]
    )
    if not matches:
        handler.send_message(chat_id, f"🔍 نتیجه‌ای برای «{_esc(q)}» یافت نشد.")
        return
    lines = [f"🔍 {len(matches)} نتیجه برای «{_esc(q)}»", "━━━━━━━━━━━━━━━━━"]
    for m in matches:
        lines.append(f"{m.user_id} | {_esc(m.display_name)} | @{_esc(m.username) or '—'}")
    lines.append("\nبرای جزئیات: /admin_user_info «شناسه»")
    handler.send_message(chat_id, "\n".join(lines))
