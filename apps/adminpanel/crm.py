"""User CRM: inspect a customer and apply audited manual overrides.

Two SuperAdmin operations live here and nowhere else:

* :func:`user_profile` — one screen with the live balance, wallet history,
  subscription, payment attempts, tool usage and past audit entries for a
  user found by Telegram id or @username;
* :func:`adjust_balance` / :func:`gift_plan` — manual wallet and subscription
  overrides, each **requiring a reason** and writing an immutable audit row.

The money guards are deliberately blunt: an adjustment may never drive a
wallet below zero, never be zero, and every failure explains itself in
Persian for the panel.
"""

from __future__ import annotations

import logging
from typing import Any

from django.utils import timezone

from apps.core.permissions import default_platform

logger = logging.getLogger(__name__)


class CrmError(Exception):
    """Raised when a CRM lookup or override cannot be completed."""


def _reason(value: str, *, admin_id: str = "") -> str:
    """Validate the audit reason (the owner may omit it; it is still logged).

    Args:
        value: Raw reason string.
        admin_id: Acting admin — the main admin is exempt, others are not.

    Returns:
        The stripped reason (``"—"`` when the owner omitted it).

    Raises:
        CrmError: When a non-owner admin sends an empty reason.
    """
    from apps.core.permissions import is_main_admin

    text = str(value or "").strip()
    if text:
        return text[:255]
    if admin_id and is_main_admin(str(admin_id)):
        return "—"
    raise CrmError("دلیل عملیات الزامی است.")


def resolve(query: str, platform: str | None = None):
    """Find a user profile by exact id or by (partial) @username.

    Args:
        query: Telegram id or username.
        platform: Platform name.

    Returns:
        The :class:`~apps.users.models.UserProfile`, or ``None``.
    """
    from apps.users.models import UserProfile

    platform = platform or default_platform()
    text = str(query or "").strip().lstrip("@")
    if not text:
        return None
    if text.isdigit():
        profile = UserProfile.objects.filter(platform=platform, user_id=text).first()
        if profile is not None:
            return profile
    return (
        UserProfile.objects.filter(platform=platform, username__iexact=text)
        .order_by("-last_seen_at")
        .first()
    )


def user_profile(*, query: str, platform: str | None = None) -> dict[str, Any]:
    """Build the full CRM payload for one customer.

    Args:
        query: Telegram id or @username.
        platform: Platform name.

    Returns:
        Dict with identity, wallet, subscription, payments, tool usage and
        audit history.

    Raises:
        CrmError: When no profile matches the query.
    """
    from django.db.models import Sum

    from apps.adminpanel.models import AdminAuditLog
    from apps.billing.models import ToolUsage
    from apps.payments.models import (
        PaymentRequest,
        PaymentRequestStatus,
        TopUp,
        TopUpStatus,
    )
    from apps.subscriptions.services import SubscriptionService
    from apps.wallet.services import WalletService

    platform = platform or default_platform()
    profile = resolve(query, platform=platform)
    if profile is None:
        raise CrmError("کاربری با این شناسه یا نام کاربری پیدا نشد.")

    user_id = profile.user_id
    subscription = SubscriptionService.get(user_id=user_id, platform=platform)
    today = timezone.localdate()

    transactions = WalletService.history(user_id=user_id, platform=platform, limit=10)

    topups = list(
        TopUp.objects.filter(platform=platform, user_id=user_id).order_by("-created_at")[:10]
    )
    requests = list(
        PaymentRequest.objects.select_related("plan")
        .filter(platform=platform, user_id=user_id)
        .order_by("-created_at")[:10]
    )
    usage_rows = list(
        ToolUsage.objects.filter(platform=platform, user_id=user_id).order_by("-created_at")[:20]
    )
    audit_rows = list(
        AdminAuditLog.objects.filter(platform=platform, target_id=user_id).order_by("-created_at")[
            :10
        ]
    )

    return {
        "user_id": user_id,
        "name": profile.display_name,
        "username": profile.username,
        "role": profile.role,
        "first_seen_at": profile.first_seen_at.isoformat() if profile.first_seen_at else "",
        "last_seen_at": profile.last_seen_at.isoformat() if profile.last_seen_at else "",
        "balance": WalletService.balance_of(user_id=user_id, platform=platform),
        "wallet_history": [
            {
                "amount": int(row.amount),
                "balance_after": int(row.balance_after),
                "type": str(row.type),
                "description": str(row.description),
                "performed_by": str(row.performed_by),
                "created_at": row.created_at.isoformat() if row.created_at else "",
            }
            for row in transactions
        ],
        "subscription": (
            {
                "plan": subscription.plan.title if subscription.plan else "",
                "plan_code": subscription.plan.code if subscription.plan else "",
                "is_active": bool(subscription.is_active),
                "is_valid": bool(subscription.is_valid),
                "expires_at": (
                    subscription.expires_at.isoformat() if subscription.expires_at else ""
                ),
                "source": subscription.source,
            }
            if subscription is not None
            else None
        ),
        "topups": [
            {
                "id": row.pk,
                "amount": int(row.amount),
                "method": row.method,
                "status": row.status,
                "created_at": row.created_at.isoformat(),
            }
            for row in topups
        ],
        "topups_paid_total": int(
            TopUp.objects.filter(
                platform=platform, user_id=user_id, status=TopUpStatus.PAID
            ).aggregate(total=Sum("amount"))["total"]
            or 0
        ),
        "payment_requests": [
            {
                "id": row.pk,
                "plan": row.plan.title if row.plan else "",
                "amount": int(row.amount),
                "status": row.status,
                "created_at": row.created_at.isoformat(),
            }
            for row in requests
        ],
        "purchases_approved": sum(
            1 for row in requests if row.status == PaymentRequestStatus.APPROVED
        ),
        "usage_today": sum(1 for row in usage_rows if row.created_at.date() == today),
        "usage": [
            {
                "scope": row.scope,
                "action": row.action,
                "created_at": row.created_at.isoformat(),
            }
            for row in usage_rows
        ],
        "audit": [
            {
                "action": row.action,
                "reason": row.reason,
                "admin_id": row.admin_id,
                "created_at": row.created_at.isoformat(),
            }
            for row in audit_rows
        ],
    }


def adjust_balance(
    *,
    admin_id: str,
    user_id: str,
    amount: int,
    reason: str,
    platform: str | None = None,
) -> dict[str, Any]:
    """Apply a signed manual wallet adjustment (audited).

    Args:
        admin_id: SuperAdmin performing the change.
        user_id: Target user id.
        amount: Signed rial amount (non-zero).
        reason: Mandatory audit reason.
        platform: Platform name.

    Returns:
        ``{user_id, amount, balance_before, balance_after}``.

    Raises:
        CrmError: Missing reason, zero/invalid amount, or an adjustment that
            would drive the balance below zero.
    """
    from apps.adminpanel.restrictions import audit
    from apps.wallet.services import WalletError, WalletService

    platform = platform or default_platform()
    reason = _reason(reason, admin_id=admin_id)
    try:
        value = int(amount)
    except (TypeError, ValueError) as exc:
        raise CrmError("مبلغ باید عدد صحیح باشد.") from exc
    if value == 0:
        raise CrmError("مبلغ نمی‌تواند صفر باشد.")

    user_id = str(user_id).strip()
    if not user_id:
        raise CrmError("شناسه کاربر الزامی است.")

    before = WalletService.balance_of(user_id=user_id, platform=platform)
    after = before + value
    if after < 0:
        raise CrmError(f"موجودی نمی‌تواند منفی شود (فعلی: {before:,}، تغییر: {value:,}).")
    try:
        WalletService.adjust(
            user_id=user_id,
            amount=value,
            platform=platform,
            description=f"اصلاح دستی مدیر: {reason}",
            performed_by=str(admin_id),
        )
    except WalletError as exc:  # pragma: no cover - guards above cover the paths
        raise CrmError(str(exc)) from exc

    audit(
        admin_id=str(admin_id),
        platform=platform,
        action="balance_adj",
        target_id=user_id,
        reason=reason,
        detail={"amount": value, "balance_before": before, "balance_after": after},
    )
    logger.info("Balance of %s adjusted by %s (%+d)", user_id, admin_id, value)
    return {
        "user_id": user_id,
        "amount": value,
        "balance_before": before,
        "balance_after": after,
    }


def gift_plan(
    *,
    admin_id: str,
    user_id: str,
    plan_code: str,
    reason: str,
    platform: str | None = None,
) -> dict[str, Any]:
    """Grant a subscription as a gift (audited, plan duration applies).

    Args:
        admin_id: SuperAdmin performing the grant.
        user_id: Target user id.
        plan_code: Code of an **active** plan.
        reason: Mandatory audit reason.
        platform: Platform name.

    Returns:
        ``{user_id, plan, expires_at, source}``.

    Raises:
        CrmError: Missing reason, unknown/inactive plan or missing user id.
    """
    from apps.adminpanel.restrictions import audit
    from apps.subscriptions.services import SubscriptionService

    platform = platform or default_platform()
    reason = _reason(reason, admin_id=admin_id)
    user_id = str(user_id).strip()
    if not user_id:
        raise CrmError("شناسه کاربر الزامی است.")
    plan = SubscriptionService.get_plan(str(plan_code or "").strip())
    if plan is None:
        raise CrmError("پلن مورد نظر یافت نشد.")
    if not plan.is_active:
        raise CrmError("این پلن بایگانی شده است و هدیه دادنی نیست.")

    subscription = SubscriptionService.activate(
        user_id=user_id, plan=plan, platform=platform, source="gift"
    )
    audit(
        admin_id=str(admin_id),
        platform=platform,
        action="gift_plan",
        target_id=user_id,
        reason=reason,
        detail={
            "plan": plan.code,
            "expires_at": subscription.expires_at.isoformat() if subscription.expires_at else "",
        },
    )
    logger.info("Gift plan %s → %s by %s", plan.code, user_id, admin_id)
    return {
        "user_id": user_id,
        "plan": plan.code,
        "expires_at": subscription.expires_at.isoformat() if subscription.expires_at else "",
        "source": subscription.source,
    }


__all__ = ["CrmError", "adjust_balance", "gift_plan", "resolve", "user_profile"]
