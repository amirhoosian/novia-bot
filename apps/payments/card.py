"""Manual card-to-card payments with admin approval.

The flow is deliberately simple and auditable:

1. the user runs ``/subscribe <plan>`` and gets the card number;
2. they transfer the money and send the receipt photo;
3. a :class:`PaymentRequest` is created and the admin is notified;
4. the admin presses ``[✅ تایید]`` or ``[❌ رد]``;
5. approval activates the subscription, rejection explains why.

Only the main admin of the active platform may decide. A sub-admin asking for
an approval is queued through the existing ``PendingApproval`` machinery.
"""

from __future__ import annotations

import logging
import os

from django.db import transaction
from django.utils import timezone

from .models import CardInfo, PaymentRequest, PaymentRequestStatus

logger = logging.getLogger(__name__)


def _safe(value) -> str:
    """Escape user-controlled text for Telegram's HTML parse mode.

    Args:
        value: Any value that ends up in a message.

    Returns:
        The escaped string (empty for ``None``).
    """
    from apps.platforms.telegram import escape_html

    return escape_html("" if value is None else value)


#: ``callback_data`` prefixes for the two decision buttons.
APPROVE_PREFIX = "pay:ok:"
REJECT_PREFIX = "pay:no:"

#: Telegram rejects files larger than this on the Bot API.
MAX_RECEIPT_BYTES = 10 * 1024 * 1024


class CardPaymentError(Exception):
    """Raised when a card payment cannot be completed."""


def payment_mode() -> str:
    """Return the active payment mode.

    Returns:
        ``card`` (manual, default) or ``bale`` (the old wallet flow).
    """
    return os.getenv("PAYMENT_MODE", "card").strip().lower() or "card"


def build_instructions(*, amount: int, card: CardInfo | None) -> str:
    """Build the card payment instructions for a specific amount.

    Args:
        amount: Amount the user must transfer.
        card: The active card.

    Returns:
        The Persian message body.

    Raises:
        CardPaymentError: When no card is configured.
    """
    if card is None:
        raise CardPaymentError(
            "💳 در حال حاضر امکان پرداخت فعال نیست.\n"
            "لطفاً کمی بعد دوباره تلاش کنید یا با پشتیبانی تماس بگیرید."
        )
    return (
        "💳 پرداخت کارت به کارت\n"
        "━━━━━━━━━━━━━━━━━\n"
        f"مبلغ: {amount:,} ریال\n"
        f"شماره کارت: {card.card_number}\n"
        f"به نام: {card.card_holder}\n"
        f"بانک: {card.bank_name or '—'}\n\n"
        "پس از واریز، تصویر رسید را همین‌جا ارسال کنید."
    )


def set_card(
    *,
    card_number: str,
    card_holder: str,
    bank_name: str,
    updated_by: str,
    daily_limit: int = 0,
) -> CardInfo:
    """Store a new active card, deactivating the previous one.

    Args:
        card_number: The 16-digit card number.
        card_holder: Name printed on the card.
        bank_name: Bank name (optional).
        updated_by: Id of the admin who set it.
        daily_limit: Optional daily cap on card top-ups in rials (``0`` = off).

    Returns:
        The newly active :class:`CardInfo`.

    Raises:
        CardPaymentError: When the card number is not plausible or the daily
            limit is invalid.
    """
    digits = "".join(ch for ch in card_number if ch.isdigit())
    if not 13 <= len(digits) <= 19:
        raise CardPaymentError("شماره کارت معتبر نیست (باید ۱۶ رقم باشد).")
    try:
        limit = int(daily_limit or 0)
    except (TypeError, ValueError) as exc:
        raise CardPaymentError("سقف روزانه باید عدد باشد.") from exc
    if limit < 0:
        raise CardPaymentError("سقف روزانه نمی‌تواند منفی باشد.")
    CardInfo.objects.filter(is_active=True).update(is_active=False)
    return CardInfo.objects.create(
        card_number=card_number.strip(),
        card_holder=card_holder.strip(),
        bank_name=bank_name.strip(),
        is_active=True,
        daily_limit=limit,
        updated_by=str(updated_by),
    )


def update_card(*, card_id: int, fields: dict, updated_by: str) -> CardInfo:
    """Edit an existing card row in place (SuperAdmin panel operation).

    Args:
        card_id: Target card id.
        fields: Any of ``card_number``/``card_holder``/``bank_name``/
            ``daily_limit``/``is_active``.
        updated_by: Id of the admin making the change.

    Returns:
        The updated :class:`CardInfo`.

    Raises:
        CardPaymentError: When the card is missing, a field is unknown or a
            value is invalid.
    """
    allowed = {"card_number", "card_holder", "bank_name", "daily_limit", "is_active"}
    unknown = set(fields) - allowed
    if unknown:
        raise CardPaymentError(f"فیلد غیرمجاز: {', '.join(sorted(unknown))}")
    card = CardInfo.objects.filter(pk=card_id).first()
    if card is None:
        raise CardPaymentError("کارت مورد نظر پیدا نشد.")
    for key, value in fields.items():
        if key == "card_number":
            digits = "".join(ch for ch in str(value) if ch.isdigit())
            if not 13 <= len(digits) <= 19:
                raise CardPaymentError("شماره کارت معتبر نیست (باید ۱۶ رقم باشد).")
            card.card_number = str(value).strip()
        elif key == "daily_limit":
            try:
                limit = int(value)
            except (TypeError, ValueError) as exc:
                raise CardPaymentError("سقف روزانه باید عدد باشد.") from exc
            if limit < 0:
                raise CardPaymentError("سقف روزانه نمی‌تواند منفی باشد.")
            card.daily_limit = limit
        elif key == "is_active":
            card.is_active = bool(value)
        else:  # card_holder / bank_name
            setattr(card, key, str(value or "").strip()[: 128 if key == "card_holder" else 64])
    card.updated_by = str(updated_by)
    card.save()
    return card


def create_request(
    *,
    user_id: str,
    platform: str,
    plan,
    amount: int,
    username: str = "",
    discount_code: str = "",
) -> PaymentRequest:
    """Create a pending payment request for a plan.

    Args:
        user_id: Buyer id.
        platform: Platform name.
        plan: The :class:`subscriptions.Plan` being bought.
        amount: Amount to charge (after any discount).
        username: Optional @username for the admin notification.
        discount_code: Promotion code applied at quote time (consumed when
            the receipt is approved).

    Returns:
        The created :class:`PaymentRequest`.
    """
    return PaymentRequest.objects.create(
        user_id=str(user_id),
        platform=platform,
        username=username,
        plan=plan,
        amount=int(amount),
        discount_code=str(discount_code or "")[:50],
    )


def admin_text(request_obj: PaymentRequest) -> str:  # noqa: D401
    """Build the Persian notification sent to the admin.

    Args:
        request_obj: The pending request.

    Returns:
        The message body (the receipt photo is sent separately).
    """
    return (
        "🔔 درخواست پرداخت جدید\n"
        "━━━━━━━━━━━━━━━━━\n"
        f"کاربر: @{_safe(request_obj.username) or '—'} ({_safe(request_obj.user_id)})\n"
        f"مبلغ: {request_obj.amount:,} ریال\n"
        f"پلن: {_safe(request_obj.plan.title)}\n"
        f"شناسه: #{request_obj.pk}\n"
        f"زمان ثبت: {timezone.localtime(request_obj.created_at):%Y-%m-%d %H:%M}"
    )


def decision_buttons(request_id: int) -> list[tuple[str, str]]:
    """Build the inline approve/reject buttons.

    Args:
        request_id: The :class:`PaymentRequest` id.

    Returns:
        ``[(label, callback_data), ...]``.
    """
    return [
        ("✅ تایید", f"{APPROVE_PREFIX}{request_id}"),
        ("❌ رد", f"{REJECT_PREFIX}{request_id}"),
    ]


def pending_requests(limit: int = 10, platform: str | None = None) -> list[PaymentRequest]:
    """Return requests waiting for a decision (newest first)."""
    query = PaymentRequest.objects.filter(status=PaymentRequestStatus.PENDING)
    if platform:
        query = query.filter(platform=str(platform))
    return list(query.select_related("plan").order_by("-created_at")[:limit])


def history_for(user_id: str, platform: str, limit: int = 10) -> list[PaymentRequest]:
    """Return a user's own payment requests (newest first)."""
    return list(
        PaymentRequest.objects.filter(user_id=str(user_id), platform=platform)
        .select_related("plan")
        .order_by("-created_at")[:limit]
    )


def approve(
    request_id: int, *, reviewer: str, platform: str | None = None
) -> tuple[PaymentRequest | None, str]:
    """Approve a request and activate the subscription.

    Args:
        request_id: The request id.
        reviewer: Id of the approving admin.

    Returns:
        ``(request, message)``; ``request`` is ``None`` when it does not exist.
    """
    from apps.adminpanel.auth import AdminAuth
    from apps.core.permissions import default_platform
    from apps.subscriptions.services import SubscriptionService

    scope = str(platform or default_platform())
    with transaction.atomic():
        obj = (
            PaymentRequest.objects.select_for_update()
            .select_related("plan")
            .filter(pk=request_id, platform=scope)
            .first()
        )
        if obj is None:
            return None, "❌ این درخواست پیدا نشد."
        identity = AdminAuth.resolve(user_id=str(reviewer), platform=scope)
        if not identity.can("payments.manage"):
            return None, "⛔️ شما دسترسی بررسی پرداخت‌ها را ندارید."
        if not obj.is_pending:
            return obj, f"ℹ️ این درخواست قبلاً {obj.get_status_display()} شده است."
        SubscriptionService.activate(
            user_id=obj.user_id,
            plan=obj.plan,
            platform=obj.platform,
            source="card",
        )
        # The coupon is consumed on approval, not at quote time: a rejected or
        # abandoned receipt must not burn a redemption.
        code = str(obj.discount_code or "")
        if code:
            from apps.billing.services import CouponService

            discount = max(0, int(obj.plan.price) - int(obj.amount))
            CouponService.consume(
                code=code, user_id=obj.user_id, platform=obj.platform, amount=discount
            )
        obj.approve(reviewer=reviewer)
    from apps.adminpanel.restrictions import record_action

    record_action(
        admin_id=reviewer,
        platform=obj.platform,
        action="payment_approved",
        target_id=str(obj.pk),
        reason="تایید رسید کارت به کارت",
        detail={"amount": int(obj.amount), "user_id": str(obj.user_id)},
        notify=True,
    )
    return obj, "✅ پرداخت تایید شد و اشتراک فعال شد."


def reject(
    request_id: int, *, reviewer: str, reason: str = "", platform: str | None = None
) -> tuple[PaymentRequest | None, str]:
    """Reject a request.

    Args:
        request_id: The request id.
        reviewer: Id of the rejecting admin.
        reason: Why it was rejected (shown to the user).

    Returns:
        ``(request, message)``; ``request`` is ``None`` when it does not exist.
    """
    from apps.adminpanel.auth import AdminAuth
    from apps.core.permissions import default_platform

    scope = str(platform or default_platform())
    with transaction.atomic():
        obj = (
            PaymentRequest.objects.select_for_update()
            .select_related("plan")
            .filter(pk=request_id, platform=scope)
            .first()
        )
        if obj is None:
            return None, "❌ این درخواست پیدا نشد."
        identity = AdminAuth.resolve(user_id=str(reviewer), platform=scope)
        if not identity.can("payments.manage"):
            return None, "⛔️ شما دسترسی بررسی پرداخت‌ها را ندارید."
        if not obj.is_pending:
            return obj, f"ℹ️ این درخواست قبلاً {obj.get_status_display()} شده است."
        obj.reject(reviewer=reviewer, reason=reason)
    from apps.adminpanel.restrictions import record_action

    record_action(
        admin_id=reviewer,
        platform=obj.platform,
        action="payment_rejected",
        target_id=str(obj.pk),
        reason=reason or "رد رسید کارت به کارت",
        detail={"amount": int(obj.amount), "user_id": str(obj.user_id)},
        notify=True,
    )
    return obj, "❌ درخواست پرداخت رد شد."


def user_notice(obj: PaymentRequest) -> str:
    """Build the message sent to the user after a decision.

    Args:
        obj: The decided request.

    Returns:
        The Persian message body.
    """
    if obj.status == PaymentRequestStatus.APPROVED:
        return "✅ پرداخت شما تایید شد و اشتراک فعال شد.\nبرای مشاهده: /my_subscription"
    reason = f"\nدلیل: {obj.admin_note}" if obj.admin_note else ""
    return f"❌ پرداخت شما رد شد.{reason}\nاگر فکر می‌کنید اشتباه شده، دوباره تلاش کنید."


def purge_old(keep_days: int = 90) -> int:
    """Delete decided requests older than ``keep_days``.

    Args:
        keep_days: Age threshold in days.

    Returns:
        Number of rows removed.
    """
    from datetime import timedelta

    cutoff = timezone.now() - timedelta(days=keep_days)
    return PaymentRequest.objects.filter(
        status__in=[PaymentRequestStatus.APPROVED, PaymentRequestStatus.REJECTED],
        created_at__lt=cutoff,
    ).delete()[0]
