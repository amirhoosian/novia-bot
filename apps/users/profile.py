"""The ``👤 حساب کاربری`` card: who am I, what do I own, what did I spend.

Everything the card shows is read live from the database so the bot view and the
WebApp can never drift: the same :func:`profile_data` feeds both.

Facts rendered:

* identity — id, username, display name, role;
* dates — registration (``first_seen_at``) and today;
* subscription — plan name and expiry;
* money — wallet balance, redeemed discount codes, loyalty points;
* AI usage — tokens consumed so far (from ``AI_QUOTAS``) when available.
"""

from __future__ import annotations

import logging
from datetime import date

logger = logging.getLogger(__name__)

#: Persian role labels, exactly as the card renders them.
ROLE_LABELS: dict[str, str] = {
    "owner": "👑 مدیر ارشد",
    "admin": "🛡 ادمین",
    "user": "کاربر عادی",
}

#: Persian amounts (thousands separated with a comma).
_TOMAN = "{:,}"


def role_label(user_id: str, platform: str) -> str:
    """Return the Persian role of a user.

    Args:
        user_id: Platform user id.
        platform: Platform name.

    Returns:
        ``مدیر ارشد`` for the owner, ``ادمین`` for a sub-admin and
        ``کاربر عادی`` for everyone else.
    """
    try:
        from apps.core.permissions import is_main_admin

        if is_main_admin(str(user_id), platform):
            return ROLE_LABELS["owner"]
        from apps.adminpanel.services import AdminService

        if AdminService.is_admin(str(user_id), platform=platform):
            return ROLE_LABELS["admin"]
    except Exception:  # pragma: no cover - a lookup failure must not break the card
        logger.debug("Role lookup failed for the profile card", exc_info=True)
    return ROLE_LABELS["user"]


def _profile(user_id: str, platform: str):
    """Return the :class:`~apps.users.models.UserProfile` row, or ``None``."""
    try:
        from apps.users.models import UserProfile

        return UserProfile.objects.filter(platform=platform, user_id=str(user_id)).first()
    except Exception:  # pragma: no cover - table missing mid-migrate
        return None


def active_subscription(user_id: str, platform: str):
    """Return the user's active subscription, or ``None``."""
    try:
        from apps.subscriptions.models import Subscription

        return (
            Subscription.objects.filter(platform=platform, user_id=str(user_id), is_active=True)
            .order_by("-expires_at")
            .first()
        )
    except Exception:  # pragma: no cover - subscriptions not migrated yet
        return None


def loyalty_points(user_id: str, platform: str) -> int:
    """Total loyalty points earned by a user.

    Points are credited from redeemed coupons (10 per redeemed code), so the
    number is derived from real activity rather than invented. Returns ``0``
    when billing is not migrated, never a guess.
    """
    return 10 * discount_codes(user_id, platform)


def discount_codes(user_id: str, platform: str) -> int:
    """How many discount/coupon codes this user has redeemed."""
    try:
        from apps.billing.models import CouponRedemption

        return int(CouponRedemption.objects.filter(platform=platform, user_id=str(user_id)).count())
    except Exception:
        return 0


def wallet_balance(user_id: str, platform: str) -> int:
    """The user's wallet balance in toman (``0`` when unavailable)."""
    try:
        from apps.wallet.services import WalletService

        return int(WalletService.balance_of(user_id=user_id, platform=platform) or 0)
    except Exception:
        return 0


def tokens_used(user_id: str, platform: str) -> int:
    """Tokens the user has consumed this month (``0`` when quotas are off)."""
    try:
        from apps.ai.usage import tokens_this_month

        return int(tokens_this_month(user_id=str(user_id), platform=platform) or 0)
    except Exception:
        return 0


def profile_data(user_id: str, platform: str) -> dict:
    """Collect every fact the account card renders.

    Args:
        user_id: Platform user id.
        platform: Platform name.

    Returns:
        A mapping with the identity, dates, subscription, money and usage
        facts. Every lookup degrades to an empty/zero value rather than
        raising, so a half-migrated database still shows a card.
    """
    profile = _profile(user_id, platform)
    subscription = active_subscription(user_id, platform)
    plan_name = ""
    expiry = ""
    if subscription is not None:
        plan_name = getattr(subscription.plan, "title", "") or getattr(
            subscription.plan, "code", ""
        )
        if subscription.expires_at:
            expiry = str(subscription.expires_at).replace("T", " ")[:10]

    return {
        "user_id": str(user_id),
        "platform": platform,
        "username": (getattr(profile, "username", "") or ""),
        "display_name": (profile.display_name if profile else "") or "",
        "role": role_label(user_id, platform),
        "registered_at": (
            str(profile.first_seen_at).replace("T", " ")[:10]
            if profile and profile.first_seen_at
            else ""
        ),
        "today": date.today().isoformat(),
        "plan": plan_name,
        "expires_at": expiry,
        "has_subscription": subscription is not None,
        "balance": wallet_balance(user_id, platform),
        "discount_codes": discount_codes(user_id, platform),
        "loyalty_points": loyalty_points(user_id, platform),
        "tokens_used": tokens_used(user_id, platform),
    }


def profile_text(user_id: str, platform: str) -> str:
    """Render the account card.

    Args:
        user_id: Platform user id.
        platform: Platform name.

    Returns:
        The Persian ``👤 حساب کاربری`` card.
    """
    d = profile_data(user_id, platform)
    lines = [
        "👤 حساب کاربری",
        "━━━━━━━━━━━━━━━━━",
        f"🆔 شناسه: {d['user_id']}",
    ]
    if d["username"]:
        lines.append(f"📱 نام کاربری: @{d['username']}")
    lines.append(f"🎭 نقش: {d['role']}")
    if d["registered_at"]:
        lines.append(f"📅 تاریخ عضویت: {d['registered_at']}")
    lines.append(f"🗓 امروز: {d['today']}")

    if d["has_subscription"]:
        lines.append("⭐ اشتراک فعال:")
        lines.append(f"   • پلن: {d['plan'] or '—'}")
        lines.append(f"   • انقضا: {d['expires_at'] or '—'}")
    else:
        lines.append("⭐ اشتراک فعال: ندارید")

    lines.append(f"💳 موجودی کیف پول: {_TOMAN.format(d['balance'])} تومان")
    lines.append(f"🎁 کدهای تخفیف استفاده‌شده: {d['discount_codes']}")
    lines.append(f"🏅 امتیاز وفاداری: {d['loyalty_points']}")
    lines.append(f"🤖 توکن مصرفی این ماه: {_TOMAN.format(d['tokens_used'])}")
    return "\n".join(lines)


__all__ = [
    "ROLE_LABELS",
    "active_subscription",
    "discount_codes",
    "loyalty_points",
    "profile_data",
    "profile_text",
    "role_label",
    "tokens_used",
    "wallet_balance",
]
