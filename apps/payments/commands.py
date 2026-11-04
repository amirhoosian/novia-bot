"""Card-to-card payment commands and the receipt/decision plumbing."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from django.utils import timezone

from . import card
from .models import PaymentRequest, PaymentRequestStatus, PendingPlanState

if TYPE_CHECKING:  # pragma: no cover - typing only
    from apps.bridge.commands import CommandHandler

logger = logging.getLogger(__name__)

DENIED = "⛔️ این بخش فقط برای مدیر اصلی است."

#: Denial shown on the inline settlement buttons (log channel or PM).
NO_ACCESS = "شما دسترسی لازم برای این عملیات را ندارید."


def _connector(platform: str):
    """Return the platform connector.

    Args:
        platform: Platform name.

    Returns:
        The connector instance.
    """
    from apps.platforms.registry import get_connector

    return get_connector(platform)


def _require_admin(handler: CommandHandler, chat_id: str, user_id: str, permission: str) -> bool:
    """Send a denial and return ``False`` when the caller lacks a permission.

    Args:
        handler: Command handler.
        chat_id: Chat id.
        user_id: Caller id.
        permission: Required granular permission.

    Returns:
        ``True`` when the caller may proceed.
    """
    from apps.adminpanel.auth import AdminAuth

    identity = AdminAuth.resolve(user_id=str(user_id), platform=handler.platform_name)
    if identity.can(permission):
        return True
    handler.send_message(
        chat_id,
        f"⛔️ فقط برای مدیر اصلی یا ادمین دارای دسترسی «{permission}» است.",
    )
    return False


# --- user side -------------------------------------------------------------


def start_card_payment(
    handler: CommandHandler, chat_id: str, user_id: str, plan, quote=None
) -> None:
    """Show the card details for a plan the user wants to buy.

    Args:
        handler: Command handler.
        chat_id: Chat id.
        user_id: Buyer id.
        plan: The chosen plan.
        quote: Optional priced :class:`~apps.subscriptions.services.Quote` —
            when given, the message shows the discounted amount and the
            coupon rides along to the receipt step.
    """
    from .models import CardInfo

    amount = int(quote.final_price) if quote is not None else int(plan.price)
    try:
        text = card.build_instructions(amount=amount, card=CardInfo.active())
    except card.CardPaymentError as exc:
        handler.send_message(chat_id, str(exc))
        return

    PendingPlan.set(
        handler.platform_name,
        user_id,
        plan.code,
        quote.discount_code if quote is not None else "",
    )
    if quote is not None and quote.discount_amount:
        text += f"\n🎁 تخفیف اعمال‌شده: {quote.discount_amount:,} ریال"
    handler.send_message(chat_id, text)


def handle_receipt(
    handler: CommandHandler,
    chat_id: str,
    user_id: str,
    *,
    image: bytes,
    filename: str = "receipt.jpg",
    mime_type: str = "",
) -> bool:
    """Turn a receipt upload into a pending :class:`PaymentRequest`.

    Args:
        handler: Command handler.
        chat_id: Chat id.
        user_id: Sender id.
        image: Raw image bytes.
        filename: Original file name.

    Returns:
        ``True`` when the upload was consumed as a receipt.
    """
    from apps.subscriptions.services import SubscriptionService

    plan_code = PendingPlan.get(handler.platform_name, user_id)
    if plan_code is None:
        return False

    plan = SubscriptionService.get_plan(plan_code)
    if plan is None:
        PendingPlan.pop(handler.platform_name, user_id)
        handler.send_message(chat_id, "❌ پلن مورد نظر پیدا نشد. دوباره /subscribe بزنید.")
        return True

    if len(image) > card.MAX_RECEIPT_BYTES:
        handler.send_message(
            chat_id,
            "❌ حجم تصویر رسید بیش از حد مجاز است.\n" "لطفاً تصویر کوچک‌تری بفرستید.",
        )
        return True
    if mime_type and not mime_type.lower().startswith("image/"):
        handler.send_message(chat_id, "❌ رسید باید به‌صورت تصویر ارسال شود.")
        return True

    from django.core.files.base import ContentFile

    # Re-price at settlement: the coupon is validated again (expiry, first
    # purchase, usage caps) so an out-of-date quote can never be approved.
    discount_code = PendingPlan.get_discount(handler.platform_name, user_id)
    quote = SubscriptionService.quote(user_id=user_id, plan=plan, discount_code=discount_code)
    request_obj = card.create_request(
        user_id=user_id,
        platform=handler.platform_name,
        plan=plan,
        amount=quote.final_price,
        discount_code=quote.discount_code,
    )
    request_obj.receipt_image.save(filename, ContentFile(image), save=True)
    PendingPlan.pop(handler.platform_name, user_id)

    delivered = _notify_admin(handler.platform_name, request_obj, image)
    handler.send_message(
        chat_id,
        (
            "✅ رسید شما ثبت شد و در صف بررسی مدیر قرار گرفت.\n"
            "پس از تایید، اشتراک شما فعال می‌شود."
            if delivered
            else "✅ رسید شما ذخیره شد، اما اعلان مدیر کامل نشد.\n"
            "لطفاً رسید را دوباره ارسال نکنید؛ بررسی مجدد انجام می‌شود."
        ),
    )
    return True


def _notify_admin(platform: str, request_obj: PaymentRequest, image: bytes) -> bool:
    """Send the receipt and decision buttons to authorized administrators.

    Args:
        platform: Platform receiving the notification.
        request_obj: The pending request.
        image: Raw receipt bytes.
    """
    from apps.adminpanel.recipients import authorized_admin_ids
    from apps.platforms.base import PlatformFile

    recipients = authorized_admin_ids(platform, "payments.manage")
    if not recipients:
        logger.error("No valid administrator recipient for payment %s", request_obj.pk)
        return False
    delivered = True
    for admin in recipients:
        try:
            connector = _connector(platform)
            sender = getattr(connector, "send_photo", None)
            if callable(sender):
                sender(admin, image, card.admin_text(request_obj))
            else:
                connector.upload_file(
                    PlatformFile(
                        content=image,
                        filename=request_obj.receipt_image.name or "receipt.jpg",
                        mime_type="image/jpeg",
                    ),
                    admin,
                    card.admin_text(request_obj),
                )
            connector.send_inline_keyboard(
                admin,
                f"💳 رسید پرداخت — #{request_obj.pk}",
                card.decision_buttons(request_obj.pk),
            )
        except Exception:
            delivered = False
            logger.exception(
                "Could not notify administrator %s about payment %s", admin, request_obj.pk
            )
    return delivered


def retry_receipt_notification(request_id: int, platform: str = "") -> bool:
    """Retry a persisted plan receipt notification without changing payment state."""
    request_obj = PaymentRequest.objects.filter(pk=request_id).first()
    if (
        request_obj is None
        or request_obj.status != PaymentRequestStatus.PENDING
        or not request_obj.receipt_image
    ):
        return False
    if platform and request_obj.platform != platform:
        return False
    return _notify_admin(request_obj.platform, request_obj, request_obj.receipt_image.read())


def handle_my_payments(handler: CommandHandler, chat_id: str, user_id: str, _cmd: str = "") -> None:
    """``/my_payments`` — the user's own payment history."""
    rows = card.history_for(user_id, handler.platform_name, limit=10)
    if not rows:
        handler.send_message(chat_id, "📄 هنوز پرداختی ثبت نشده است.\nبرای خرید: /subscribe")
        return
    icons = {
        PaymentRequestStatus.PENDING: "⏳",
        PaymentRequestStatus.APPROVED: "✅",
        PaymentRequestStatus.REJECTED: "❌",
    }
    lines = ["📄 پرداخت‌های من:", ""]
    for row in rows:
        lines.append(
            f"{icons.get(row.status, '•')} #{row.pk} — {row.plan.title} — " f"{row.amount:,} ریال"
        )
        lines.append(f"   {row.get_status_display()}")
    handler.send_message(chat_id, "\n".join(lines))


# --- admin side ------------------------------------------------------------


def handle_admin_payments(
    handler: CommandHandler, chat_id: str, user_id: str, _cmd: str = ""
) -> None:
    """``/admin_payments`` — pending requests with approve/reject buttons."""
    if not _require_admin(handler, chat_id, user_id, "payments.view"):
        return
    rows = card.pending_requests(limit=10, platform=handler.platform_name)
    if not rows:
        handler.send_message(chat_id, "✅ هیچ درخواست پرداختی در انتظار نیست.")
        return
    lines = ["💳 درخواست‌های در انتظار تایید:", ""]
    for row in rows:
        lines.append(
            f"#{row.pk} — {card._safe(row.plan.title)} — {row.amount:,} ریال "
            f"— @{card._safe(row.username or row.user_id)}"
        )
    handler.send_message(chat_id, "\n".join(lines))
    for row in rows:
        try:
            _connector(handler.platform_name).send_inline_keyboard(
                str(chat_id),
                f"💳 رسید پرداخت — #{row.pk}",
                card.decision_buttons(row.pk),
            )
        except Exception:
            logger.exception("Could not send decision buttons for %s", row.pk)


def handle_admin_setcard(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/admin_setcard <number> <holder> <bank>`` — rotate the card."""
    from apps.adminpanel.auth import AdminAuth

    identity = AdminAuth.resolve(user_id=str(user_id), platform=handler.platform_name)
    if not identity.can("settings.manage"):
        handler.send_message(chat_id, "⛔️ تغییر اطلاعات پرداخت فقط برای مدیر اصلی (مالک) است.")
        return
    parts = cmd.split()
    if len(parts) < 3:
        handler.send_message(
            chat_id,
            "ℹ️ نحوه استفاده:\n/admin_setcard «شماره کارت» «نام صاحب حساب» [بانک]\n\n"
            "مثال: /admin_setcard 6037991234567890 علی رضایی ملل",
        )
        return
    number, holder = parts[1], parts[2]
    bank = " ".join(parts[3:]) if len(parts) > 3 else ""
    try:
        saved = card.set_card(
            card_number=number, card_holder=holder, bank_name=bank, updated_by=user_id
        )
    except card.CardPaymentError as exc:
        handler.send_message(chat_id, f"❌ {exc}")
        return
    handler.send_message(
        chat_id,
        f"✅ کارت جدید ثبت شد.\nشماره کارت: {saved.card_number}\nبه نام: {saved.card_holder}",
    )


def handle_admin_payment_info(
    handler: CommandHandler, chat_id: str, user_id: str, cmd: str
) -> None:
    """``/admin_payment_info <id>`` — details of one request."""
    if not _require_admin(handler, chat_id, user_id, "payments.view"):
        return
    parts = cmd.split()
    if len(parts) < 2:
        handler.send_message(chat_id, "ℹ️ نحوه استفاده: /admin_payment_info «شناسه»")
        return
    row = (
        PaymentRequest.objects.filter(pk=parts[1], platform=handler.platform_name)
        .select_related("plan")
        .first()
    )
    if row is None:
        handler.send_message(chat_id, "❌ درخواست پیدا نشد.")
        return
    lines = [
        f"💳 درخواست #{row.pk}",
        "",
        f"کاربر: @{card._safe(row.username) or '—'} ({card._safe(row.user_id)})",
        f"پلن: {card._safe(row.plan.title)}",
        f"مبلغ: {row.amount:,} ریال",
        f"وضعیت: {row.get_status_display()}",
        f"تاریخ: {row.created_at:%Y-%m-%d %H:%M}",
    ]
    if row.receipt_image:
        lines.append("رسید: ثبت شده ✅")
    if row.admin_note:
        lines.append(f"یادداشت: {row.admin_note}")
    handler.send_message(chat_id, "\n".join(lines))


def handle_admin_payment_history(
    handler: CommandHandler, chat_id: str, user_id: str, _cmd: str = ""
) -> None:
    """``/admin_payment_history`` — every request, decided or not."""
    if not _require_admin(handler, chat_id, user_id, "payments.view"):
        return
    rows = list(
        PaymentRequest.objects.filter(platform=handler.platform_name)
        .select_related("plan")
        .order_by("-created_at")[:20]
    )
    if not rows:
        handler.send_message(chat_id, "📄 هیچ پرداختی ثبت نشده است.")
        return
    icons = {
        PaymentRequestStatus.PENDING: "⏳",
        PaymentRequestStatus.APPROVED: "✅",
        PaymentRequestStatus.REJECTED: "❌",
    }
    lines = ["📄 تاریخچه پرداخت‌ها:", ""]
    for row in rows:
        lines.append(
            f"{icons.get(row.status, '•')} #{row.pk} — {row.user_id} — "
            f"{row.plan.title} — {row.amount:,} ریال"
        )
    handler.send_message(chat_id, "\n".join(lines))


# --- inline decision buttons ----------------------------------------------


def handle_decision_callback(
    *,
    platform: str,
    callback_data: str,
    callback_query_id: str,
    user_id: str,
    chat_id: str,
) -> None:
    """Approve or reject a payment from an inline button press.

    Args:
        platform: Platform name.
        callback_data: ``pay:ok:<id>`` or ``pay:no:<id>``.
        callback_query_id: Id used to acknowledge the press.
        user_id: Id of the admin who pressed.
        chat_id: Chat the button belongs to.
    """
    from apps.adminpanel.auth import AdminAuth

    identity = AdminAuth.resolve(user_id=str(user_id), platform=platform)
    if not identity.can("payments.manage"):
        _answer(platform, callback_query_id, NO_ACCESS, alert=True)
        return

    approved = callback_data.startswith(card.APPROVE_PREFIX)
    try:
        request_id = int(callback_data.rsplit(":", 1)[-1])
    except (TypeError, ValueError):
        _answer(platform, callback_query_id, "داده پرداخت نامعتبر است.", alert=True)
        return

    if approved:
        obj, message = card.approve(request_id, reviewer=user_id, platform=platform)
    else:
        obj, message = card.reject(
            request_id, reviewer=user_id, reason="توسط مدیر رد شد", platform=platform
        )

    _answer(platform, callback_query_id, message[:200], alert=message.startswith(("ℹ️", "❌")))

    if obj is not None:
        try:
            _connector(platform).send_message(obj.user_id, card.user_notice(obj))
        except Exception:  # pragma: no cover
            logger.exception("Could not notify the payer")


def _answer(platform: str, callback_query_id: str, text: str, *, alert: bool = False) -> None:
    """Acknowledge a button press (best effort, never raises).

    Args:
        platform: Platform name.
        callback_query_id: Press id to answer.
        text: Toast text.
        alert: Show a popup alert instead of a toast (used for denials and
            already-settled presses).
    """
    try:
        _connector(platform).answer_callback_query(callback_query_id, text, show_alert=alert)
    except TypeError:
        try:
            _connector(platform).answer_callback_query(callback_query_id, text)
        except Exception:  # pragma: no cover - toast is best-effort
            logger.debug("Could not answer callback")
    except Exception:  # pragma: no cover - toast is best-effort
        logger.debug("Could not answer callback")


def handle_topup_decision(
    *,
    platform: str,
    callback_data: str,
    callback_query_id: str,
    user_id: str,
    chat_id: str,
) -> None:
    """Approve or reject a card-to-card **wallet top-up** from an inline button.

    Works from the owner's PM *and* from the log-channel card: the owner and
    any sub-admin holding the ``wallet`` permission may decide — never a
    plain user, and never a sub-admin without that permission (the
    permission boundary is re-checked here, not just hidden in the UI).
    A press on an already settled request is answered as an alert and
    changes nothing (idempotency guard).

    Args:
        platform: Platform name.
        callback_data: ``top:ok:<id>`` or ``top:no:<id>``.
        callback_query_id: Id used to acknowledge the press.
        user_id: Id of the admin who pressed.
        chat_id: Chat the button belongs to.
    """
    from apps.adminpanel.auth import AdminAuth

    from .topup import APPROVE_PREFIX, REJECT_PREFIX, TopUpService

    identity = AdminAuth.resolve(user_id=str(user_id), platform=platform)
    if not identity.can("payments.manage"):
        _answer(platform, callback_query_id, NO_ACCESS, alert=True)
        return

    try:
        topup_id = int(callback_data.rsplit(":", 1)[-1])
    except (TypeError, ValueError):
        _answer(platform, callback_query_id, "داده شارژ نامعتبر است.", alert=True)
        return

    if callback_data.startswith(APPROVE_PREFIX):
        _, message = TopUpService.approve(topup_id=topup_id, reviewer=user_id, platform=platform)
    elif callback_data.startswith(REJECT_PREFIX):
        _, message = TopUpService.reject(
            topup_id=topup_id,
            reviewer=user_id,
            reason="توسط مدیر رد شد",
            platform=platform,
        )
    else:  # pragma: no cover - the router only routes registered prefixes
        return

    # "ℹ️ قبلاً …" means the row was already settled → an alert popup makes
    # the idempotent no-op visible instead of looking like a second credit.
    _answer(platform, callback_query_id, message[:200], alert=message.startswith("ℹ️"))


class PendingPlan:
    """Remembers the plan (and coupon) a user is about to pay for.

    Backed by the database (``PendingPlanState``) so the plan/coupon
    association survives worker switches.
    """

    #: How long a pending plan stays valid (seconds).
    PENDING_TTL_SECONDS = 15 * 60

    @classmethod
    def _expiry(cls):
        return timezone.now() + timezone.timedelta(seconds=cls.PENDING_TTL_SECONDS)

    @classmethod
    def _drop(cls, row: PendingPlanState) -> None:
        PendingPlanState.objects.filter(pk=row.pk).delete()

    @classmethod
    def _live(cls, platform: str, user_id: str) -> PendingPlanState | None:
        row = PendingPlanState.objects.filter(platform=platform, user_id=str(user_id)).first()
        if row is None:
            return None
        if row.is_expired:
            cls._drop(row)
            return None
        return row

    @classmethod
    def set(cls, platform: str, user_id: str, plan_code: str, discount_code: str = "") -> None:
        """Remember the plan (and coupon) the user is paying for."""
        PendingPlanState.objects.update_or_create(
            platform=platform,
            user_id=str(user_id),
            defaults={
                "plan_code": plan_code,
                "discount_code": str(discount_code or "").strip(),
                "expires_at": cls._expiry(),
            },
        )

    @classmethod
    def pop(cls, platform: str, user_id: str) -> str | None:
        """Return and forget the pending plan (the coupon is kept)."""
        row = cls._live(platform, user_id)
        if row is None:
            return None
        plan_code = row.plan_code
        cls._drop(row)
        return plan_code

    @classmethod
    def pop_discount(cls, platform: str, user_id: str) -> str:
        """Return and forget the pending coupon code (``""`` when none)."""
        row = cls._live(platform, user_id)
        if row is None:
            return ""
        discount_code = row.discount_code
        cls._drop(row)
        return discount_code

    @classmethod
    def get(cls, platform: str, user_id: str) -> str | None:
        """Return the pending plan without forgetting it."""
        row = cls._live(platform, user_id)
        return row.plan_code if row else None

    @classmethod
    def get_discount(cls, platform: str, user_id: str) -> str:
        """Return the pending coupon without forgetting the plan state."""
        row = cls._live(platform, user_id)
        return str(row.discount_code or "") if row else ""

    @classmethod
    def clear_all(cls) -> None:
        """Forget every pending plan (tests, shutdown)."""
        PendingPlanState.objects.all().delete()

    @classmethod
    def reap_expired(cls) -> int:
        """Delete expired pending plan states."""
        from django.utils import timezone

        rows = list(PendingPlanState.objects.filter(expires_at__lt=timezone.now()))
        if not rows:
            return 0
        count = len(rows)
        PendingPlanState.objects.filter(pk__in=[r.pk for r in rows]).delete()
        return count
