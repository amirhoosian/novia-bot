"""Wallet top-ups: online gateway payments and card-to-card receipts.

Two ways to add money to a wallet, both ending in the same operation — a
single credited :class:`apps.wallet.services.WalletTransaction`:

* **online gateway** — :class:`~apps.payments.models.TopUp` row gets an
  ``authority``, the browser is sent to the gateway, and the money is only
  credited after :meth:`TopUpService.complete_gateway` asks the gateway
  itself (never the client);
* **card-to-card** — the row waits for a receipt, the owner is notified with
  ``[✅ تایید]`` / ``[❌ رد]`` buttons, and approval credits the wallet.

Every path is guarded twice: :attr:`TopUp.is_paid` makes crediting
idempotent (a replayed callback credits once), and the sales window in
:mod:`apps.core.bot_settings` can pause top-ups without a redeploy.
"""

from __future__ import annotations

import logging

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from apps.core import bot_settings
from apps.core.permissions import default_platform

from . import gateways
from .models import CardInfo, PendingTopUpState, TopUp, TopUpMethod, TopUpStatus

logger = logging.getLogger(__name__)

#: Smallest accepted top-up (10,000 rials).
MIN_TOPUP_AMOUNT = 10_000

#: Largest accepted top-up — big enough for a year of plans, small enough to
#: keep a compromised account from moving a fortune through this endpoint.
MAX_TOPUP_AMOUNT = 100_000_000

#: Telegram rejects receipt images larger than this.
MAX_RECEIPT_BYTES = 10 * 1024 * 1024

#: ``callback_data`` prefixes for the admin decision buttons.
APPROVE_PREFIX = "top:ok:"
REJECT_PREFIX = "top:no:"

#: Text shown when the SuperAdmin paused sales.
SALES_PAUSED = "فروش در حال حاضر متوقف است؛ لطفاً کمی بعد دوباره تلاش کنید."


class TopUpError(Exception):
    """Raised when a top-up cannot be created or settled."""


SUPPORTED_RECEIPT_MIME: dict[str, str] = {
    "image/jpeg": "JPEG",
    "image/png": "PNG",
    "image/gif": "GIF",
    "image/webp": "WEBP",
    "image/bmp": "BMP",
    "image/tiff": "TIFF",
}


def _validate_receipt_image(data: bytes, mime_type: str) -> str:
    """Validate the declared and detected type of an uploaded receipt.

    Args:
        data: Receipt bytes.
        mime_type: Incoming Telegram/WebApp MIME type, if available.

    Returns:
        The verified MIME type.

    Raises:
        TopUpError: When the receipt is not a supported image.
    """
    declared = str(mime_type or "").split(";", 1)[0].strip().lower()
    if declared == "image/jpg":
        declared = "image/jpeg"
    if declared not in {"", "application/octet-stream", *SUPPORTED_RECEIPT_MIME}:
        raise TopUpError("❌ رسید باید تصویر معتبر باشد.\nReceipt must be a supported image.")
    from io import BytesIO

    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(BytesIO(data)) as image:
            detected = next(
                (
                    mime
                    for mime, image_format in SUPPORTED_RECEIPT_MIME.items()
                    if image_format == str(image.format or "").upper()
                ),
                "",
            )
            image.verify()
    except (Image.DecompressionBombError, OSError, UnidentifiedImageError, ValueError):
        detected = ""
    if not detected or (declared.startswith("image/") and declared != detected):
        raise TopUpError("❌ رسید باید تصویر معتبر باشد.\nReceipt must be a valid image file.")
    return detected


def decision_buttons(topup_id: int) -> list[tuple[str, str]]:
    """Build the inline approve/reject buttons for a card top-up.

    Args:
        topup_id: The :class:`TopUp` id.

    Returns:
        ``[(label, callback_data), ...]``.
    """
    return [
        ("✅ تایید شارژ", f"{APPROVE_PREFIX}{topup_id}"),
        ("❌ رد شارژ", f"{REJECT_PREFIX}{topup_id}"),
    ]


def _connector(platform: str):
    """Return the platform connector (best effort, never raises here)."""
    from apps.platforms.registry import get_connector

    return get_connector(platform)


def _notify(platform: str, chat_id: str, text: str, buttons=None) -> bool:
    """Send a message to a user/admin, swallowing transport failures.

    Args:
        platform: Platform name.
        chat_id: Target chat.
        text: Message body.
        buttons: Optional ``[(label, callback_data), ...]`` row.

    Returns:
        ``True`` when the platform accepted the notification.
    """
    try:
        connector = _connector(platform)
        if buttons:
            connector.send_inline_keyboard(chat_id, text, buttons)
        else:
            connector.send_message(chat_id, text)
        return True
    except Exception:  # pragma: no cover - a notification must never break a save
        logger.exception("Could not send the top-up notice to %s", chat_id)
        return False


def _send_receipt(
    connector, chat_id: str, data: bytes, filename: str, caption: str, mime_type: str
) -> None:
    """Send a receipt attachment through the connector's media API."""
    sender = getattr(connector, "send_photo", None)
    if callable(sender) and mime_type in {"image/jpeg", "image/png"}:
        sender(chat_id, data, caption)
        return
    from apps.platforms.base import PlatformFile

    connector.upload_file(
        PlatformFile(
            content=data,
            filename=filename or "receipt",
            mime_type=mime_type,
        ),
        chat_id,
        caption,
    )


class TopUpService:
    """Create, settle and decide wallet top-ups."""

    # --- configuration ----------------------------------------------------

    @staticmethod
    def config() -> dict:
        """Return what the Mini App needs to render the top-up screen.

        Returns:
            Limits, the active gateway (``""`` → card only) and the active
            card details (``None`` when none is configured).
        """
        try:
            card = TopUpService.card_details()
        except TopUpError:
            card = None
        return {
            "gateway": gateways.configured_gateway_name(),
            "gateway_label": (
                gateways.GATEWAYS[gateways.configured_gateway_name()].label
                if gateways.configured_gateway_name()
                else ""
            ),
            "min_amount": MIN_TOPUP_AMOUNT,
            "max_amount": MAX_TOPUP_AMOUNT,
            "sales_open": bot_settings.sales_open(),
            "card": (
                {
                    "number": card["number"],
                    "holder": card["holder"],
                    "bank": card["bank"],
                    "daily_limit": card["daily_limit"],
                }
                if card is not None
                else None
            ),
        }

    @staticmethod
    def card_details() -> dict[str, str | int]:
        """Return validated details for the active card-to-card method.

        Returns:
            Centralized card number, holder, bank, and daily limit.

        Raises:
            TopUpError: If card payments are disabled or misconfigured.
        """
        card = CardInfo.active()
        if card is None:
            raise TopUpError(
                "💳 پرداخت کارت به کارت در حال حاضر فعال نیست.\n"
                "Card-to-card payment is currently unavailable."
            )
        digits = "".join(character for character in card.card_number if character.isdigit())
        if not 13 <= len(digits) <= 19 or not card.card_holder.strip():
            raise TopUpError(
                "💳 اطلاعات کارت پرداخت ناقص یا نامعتبر است؛ لطفاً با پشتیبانی تماس بگیرید.\n"
                "Payment card details are invalid; please contact support."
            )
        return {
            "number": card.card_number,
            "holder": card.card_holder,
            "bank": card.bank_name,
            "daily_limit": int(card.daily_limit or 0),
        }

    # --- creation ---------------------------------------------------------

    @staticmethod
    def _assert_card_daily_limit(amount: int) -> None:
        """Refuse a card top-up that would pass the card's daily cap.

        The cap lives on :class:`~apps.payments.models.CardInfo.daily_limit`
        (``0`` = unlimited) and counts today's card top-ups that are not
        rejected — pending receipts spend the budget too, otherwise a burst
        of uploads would sidestep the limit.

        Args:
            amount: Amount being requested, in rials.

        Raises:
            TopUpError: When the cap would be exceeded.
        """
        from django.db.models import Sum

        card = CardInfo.active()
        if card is None or int(card.daily_limit or 0) <= 0:
            return
        today = timezone.localdate()
        spent = (
            TopUp.objects.filter(
                method=TopUpMethod.CARD,
                created_at__date=today,
            )
            .exclude(status=TopUpStatus.REJECTED)
            .aggregate(total=Sum("amount"))["total"]
            or 0
        )
        if int(spent) + int(amount) > int(card.daily_limit):
            raise TopUpError(
                "⛔️ سقف روزانه شارژ کارت به کارت تکمیل شده است.\n"
                f"سقف امروز: {int(card.daily_limit):,} ریال — فردا دوباره تلاش کنید."
            )

    @staticmethod
    def create(
        *,
        user_id: str,
        amount: int,
        platform: str | None = None,
        method: str = "auto",
        callback_url: str = "",
        username: str = "",
    ) -> TopUp:
        """Create a top-up, requesting a gateway payment when available.

        Args:
            user_id: Who is topping up.
            amount: Amount in rials.
            platform: Platform name (defaults to the active platform).
            method: ``auto`` (gateway if configured, else card), ``gateway``
                (must be configured) or ``card``.
            callback_url: Absolute redirect URL for a gateway payment.
            username: Optional @username for the admin notification.

        Returns:
            The created :class:`TopUp` — with ``authority``/``start_url``
            filled in for a gateway payment.

        Raises:
            TopUpError: On a bad amount, paused sales, an unavailable
                gateway/card, or a gateway refusal.
        """
        if not bot_settings.sales_open():
            raise TopUpError(SALES_PAUSED)
        try:
            value = int(amount)
        except (TypeError, ValueError) as exc:
            raise TopUpError("مبلغ نامعتبر است.") from exc
        if value < MIN_TOPUP_AMOUNT or value > MAX_TOPUP_AMOUNT:
            raise TopUpError(
                f"مبلغ باید بین {MIN_TOPUP_AMOUNT:,} و {MAX_TOPUP_AMOUNT:,} ریال باشد."
            )

        platform = (platform or default_platform()).strip().lower()
        gateway = gateways.get_gateway()
        chosen = (method or "auto").strip().lower()

        if chosen == "card":
            use_gateway = False
        elif chosen == "gateway":
            if gateway is None:
                raise TopUpError("درگاه پرداخت آنلاین فعال نیست.")
            use_gateway = True
        else:  # auto
            use_gateway = gateway is not None

        if not use_gateway:
            TopUpService.card_details()
            TopUpService._assert_card_daily_limit(value)

        topup = TopUp.objects.create(
            platform=platform,
            user_id=str(user_id),
            username=str(username or ""),
            amount=value,
            method=TopUpMethod.CARD,
            status=TopUpStatus.PENDING,
        )
        from apps.logs.models import EventLog
        from apps.logs.services import EventLogService

        EventLogService.record(
            event=EventLog.TOPUP_ATTEMPT,
            summary=(
                "{who} — درخواست شارژ "
                + f"{value:,} ریال ({'درگاه پرداخت' if use_gateway else 'کارت به کارت'})"
            ),
            user_id=str(user_id),
            platform=platform,
            username=str(username or ""),
            detail={
                "amount": value,
                "method": "gateway" if use_gateway else "card",
                "topup_id": topup.pk,
            },
            ref_kind="topup",
            ref_id=str(topup.pk),
        )

        if not use_gateway:
            return topup

        assert gateway is not None  # narrowed by use_gateway above
        topup.method = TopUpMethod.ZARINPAL if gateway.name == "zarinpal" else TopUpMethod.IDPAY
        try:
            authority, start_url = gateway.request_payment(
                amount=value,
                callback_url=callback_url,
                description="شارژ کیف پول نویدیا",
                order_id=str(topup.pk),
            )
        except gateways.GatewayError:
            # No money moved: drop the row and let the caller fall back to
            # showing the card number instead of a dead payment button.
            topup.delete()
            raise
        topup.authority = authority[:64]
        topup.start_url = start_url[:512]
        topup.save(update_fields=["method", "authority", "start_url"])
        return topup

    @staticmethod
    def attach_receipt(
        *,
        topup_id: int,
        user_id: str,
        filename: str,
        data: bytes,
        platform: str | None = None,
        mime_type: str = "",
    ) -> TopUp:
        """Attach a card-to-card receipt and notify the owner.

        Args:
            topup_id: The pending card top-up.
            user_id: Who uploaded the receipt (must own the row).
            filename: Original file name.
            data: Raw image bytes.
            platform: Optional platform scope for the ownership check.
            mime_type: Optional media MIME type supplied by the connector.

        Returns:
            The updated :class:`TopUp`.

        Raises:
            TopUpError: When the row is missing, owned by somebody else, not
                a card top-up, already decided, or the image is too large.
        """
        topup = TopUp.objects.filter(pk=topup_id).first()
        if topup is None:
            raise TopUpError("درخواست شارژ پیدا نشد.")
        if topup.user_id != str(user_id):
            raise TopUpError("این درخواست متعلق به شما نیست.")
        if platform and topup.platform != str(platform):
            raise TopUpError("این درخواست متعلق به این پلتفرم نیست.")
        if topup.method != TopUpMethod.CARD:
            raise TopUpError("این درخواست از طریق درگاه آنلاین پیگیری می‌شود.")
        if topup.is_decided:
            raise TopUpError(f"این درخواست قبلاً {topup.get_status_display()} شده است.")
        if len(data) > MAX_RECEIPT_BYTES:
            raise TopUpError("حجم تصویر رسید بیش از حد مجاز است.")
        _validate_receipt_image(data, mime_type)

        topup.receipt_image.save(filename or "receipt.jpg", ContentFile(data), save=True)
        topup.status = TopUpStatus.RECEIPT
        topup.save(update_fields=["status", "receipt_image", "updated_at"])

        admin_notified = TopUpService.retry_receipt_notification(topup=topup, data=data)
        user_text = (
            "✅ رسید شما ثبت شد و در صف بررسی مدیر قرار گرفت.\n"
            "پس از تایید، مبلغ به کیف پول شما اضافه می‌شود."
        )
        if not admin_notified:
            user_text = (
                "✅ رسید شما ذخیره شد، اما ارسال خودکار اعلان مدیر کامل نشد.\n"
                "لطفاً رسید را دوباره ارسال نکنید؛ بررسی مجدد انجام می‌شود."
            )
        _notify(topup.platform, topup.user_id, user_text)

        # The log channel gets the same decision, inline: its card carries
        # [✅ تایید و شارژ] / [❌ رد درخواست] and remembers its own message id
        # so settlement can rewrite it in place. Failures degrade to a
        # channel_error event — the receipt itself is already stored.
        from apps.logs import channel
        from apps.logs.models import EventLog
        from apps.logs.services import EventLogService

        channel_message_id = channel.send_topup_approval(topup)
        if channel_message_id:
            topup.channel_message_id = channel_message_id[:64]
            topup.save(update_fields=["channel_message_id", "updated_at"])
        EventLogService.record(
            event=EventLog.TOPUP_RECEIPT,
            summary=f"🧾 {{who}} — رسید شارژ #{topup.pk} ثبت شد ({topup.amount:,} ریال)",
            user_id=str(topup.user_id),
            platform=topup.platform,
            username=topup.username,
            detail={"amount": int(topup.amount), "topup_id": topup.pk},
            ref_kind="topup",
            ref_id=str(topup.pk),
            dispatch=False,
        )
        return topup

    @staticmethod
    def retry_receipt_notification(*, topup: TopUp, data: bytes | None = None) -> bool:
        """Retry delivery of a persisted receipt to the configured admin.

        Args:
            topup: A card top-up in the receipt-waiting state.
            data: Optional bytes override; otherwise the stored receipt is read.

        Returns:
            ``True`` only when both the attachment and decision buttons were
            accepted by the platform connector.
        """
        if topup.status != TopUpStatus.RECEIPT or not topup.receipt_image:
            return False
        from apps.adminpanel.recipients import authorized_admin_ids

        recipients = [
            value
            for value in authorized_admin_ids(topup.platform, "payments.manage")
            if value.lstrip("-").isdigit()
        ]
        if not recipients:
            logger.error("Cannot notify top-up %s: no valid administrator recipient", topup.pk)
            return False
        payload = data if data is not None else topup.receipt_image.read()
        mime_type = _validate_receipt_image(payload, "")
        caption = (
            "🔔 درخواست شارژ کیف پول\n"
            "━━━━━━━━━━━━━━━━━\n"
            f"کاربر: {topup.username or '—'} ({topup.user_id})\n"
            f"مبلغ: {topup.amount:,} ریال\n"
            f"شناسه: #{topup.pk}\n"
            f"زمان ثبت: {timezone.localtime(topup.updated_at):%Y-%m-%d %H:%M}"
        )
        delivered = True
        for admin in recipients:
            try:
                connector = _connector(topup.platform)
                _send_receipt(
                    connector, admin, payload, topup.receipt_image.name, caption, mime_type
                )
                connector.send_inline_keyboard(
                    admin,
                    f"💳 رسید شارژ — #{topup.pk}",
                    decision_buttons(topup.pk),
                )
            except Exception:
                delivered = False
                logger.exception("Could not deliver receipt notification to %s", admin)
        return delivered

    # --- settlement -------------------------------------------------------

    @staticmethod
    def complete_gateway(*, topup: TopUp, ref: str = "") -> tuple[TopUp, bool]:
        """Verify a gateway payment and credit the wallet exactly once.

        Args:
            topup: The row whose ``authority`` is being reported.
            ref: Gateway reference id (kept when verification returns none).

        Returns:
            ``(topup, credited)`` — ``credited`` is ``False`` when the row was
            already paid (a replayed callback must not credit twice).

        Raises:
            TopUpError: When the gateway says the payment did not happen.
        """
        if topup.is_paid:
            return topup, False

        gateway = gateways.get_gateway()
        if gateway is None or gateway.name != topup.method:
            raise TopUpError("درگاه این درخواست فعال نیست.")

        paid, gateway_ref, message = gateway.verify(
            amount=topup.amount, authority=topup.authority, order_id=str(topup.pk)
        )
        if not paid:
            topup.status = TopUpStatus.EXPIRED
            topup.admin_note = message[:500]
            topup.save(update_fields=["status", "admin_note", "updated_at"])
            raise TopUpError(f"پرداخت تایید نشد: {message}")

        topup.gateway_ref = (gateway_ref or ref)[:64]
        topup.save(update_fields=["gateway_ref", "updated_at"])
        credited = TopUpService._credit(topup, reviewer="system", note=message)
        return topup, credited

    @staticmethod
    def _credit(topup: TopUp, *, reviewer: str, note: str) -> bool:
        """Mark a row paid and deposit the money (idempotent).

        Args:
            topup: Row to settle.
            reviewer: Admin id or ``system``.
            note: Note stored with the decision.

        Returns:
            ``True`` when this call moved the money, ``False`` when it was
            already credited.
        """
        from apps.wallet.services import WalletService

        with transaction.atomic():
            locked = TopUp.objects.select_for_update().get(pk=topup.pk)
            if locked.status not in {TopUpStatus.PENDING, TopUpStatus.RECEIPT}:
                topup.refresh_from_db()
                return False
            now = timezone.now()
            # WalletService uses a nested transaction and a locked wallet row.
            # The top-up is marked paid only after the ledger credit succeeds;
            # the outer transaction commits both state changes together.
            WalletService.deposit(
                user_id=locked.user_id,
                amount=locked.amount,
                platform=locked.platform,
                description=f"شارژ کیف پول (درخواست #{locked.pk})",
                performed_by=str(reviewer) or "system",
            )
            locked.status = TopUpStatus.PAID
            locked.paid_at = now
            locked.reviewed_at = now
            locked.reviewed_by = str(reviewer)[:191] or "system"
            locked.admin_note = str(note)[:500]
            locked.save(
                update_fields=[
                    "status",
                    "paid_at",
                    "reviewed_at",
                    "reviewed_by",
                    "admin_note",
                    "updated_at",
                ]
            )
        topup.refresh_from_db()
        return True

    # --- admin decisions ---------------------------------------------------

    @staticmethod
    def _edit_channel(topup: TopUp, *, approved: bool, reviewer: str) -> None:
        """Rewrite the log-channel approval card after a decision (best effort).

        Args:
            topup: The decided row — carries ``channel_message_id`` when the
                card was posted to the channel.
            approved: ``True`` for an approval, ``False`` for a rejection.
            reviewer: Admin id who decided.
        """
        if not str(getattr(topup, "channel_message_id", "") or ""):
            return
        try:
            from apps.logs import channel

            channel.update_topup_decision(topup, approved=approved, reviewer=str(reviewer))
        except Exception:  # pragma: no cover - the settlement already happened
            logger.exception("Could not update the channel card for top-up #%s", topup.pk)

    @staticmethod
    def approve(
        *, topup_id: int, reviewer: str, platform: str | None = None
    ) -> tuple[TopUp | None, str]:
        """Approve a card top-up and credit the wallet.

        Args:
            topup_id: The :class:`TopUp` id.
            reviewer: Id of the approving admin.

        Returns:
            ``(topup, message)``; ``topup`` is ``None`` when it does not exist.
        """
        from apps.adminpanel.auth import AdminAuth
        from apps.core.permissions import default_platform

        scope = str(platform or default_platform())
        topup = TopUp.objects.filter(pk=topup_id, platform=scope).first()
        if topup is None:
            return None, "❌ این درخواست پیدا نشد."
        identity = AdminAuth.resolve(user_id=str(reviewer), platform=scope)
        if not identity.can("payments.manage"):
            return None, "⛔️ شما دسترسی بررسی پرداخت‌ها را ندارید."
        if topup.is_paid:
            TopUpService._edit_channel(topup, approved=True, reviewer=reviewer)
            return topup, f"ℹ️ این درخواست قبلاً {topup.get_status_display()} شده است."
        if topup.status != TopUpStatus.RECEIPT:
            return topup, "ℹ️ هنوز رسیدی برای این درخواست ثبت نشده است."

        try:
            credited = TopUpService._credit(topup, reviewer=reviewer, note="تایید مدیر")
        except Exception:
            logger.exception("Could not credit wallet for top-up #%s", topup.pk)
            topup.refresh_from_db()
            return topup, "⚠️ شارژ انجام نشد و درخواست در وضعیت انتظار باقی ماند؛ دوباره تلاش کنید."
        topup.refresh_from_db()
        TopUpService._edit_channel(topup, approved=True, reviewer=reviewer)
        if credited:
            from apps.adminpanel.restrictions import record_action

            record_action(
                admin_id=reviewer,
                platform=topup.platform,
                action="topup_approved",
                target_id=str(topup.pk),
                reason="تایید رسید شارژ کارت به کارت",
                detail={"amount": int(topup.amount), "user_id": str(topup.user_id)},
                notify=True,
            )
            _notify(
                topup.platform,
                topup.user_id,
                f"✅ شارژ کیف پول شما تایید شد.\nمبلغ: {topup.amount:,} ریال\n"
                f"موجودی فعلی را در 👛 کیف پول ببینید.",
            )
            return topup, "✅ شارژ تایید شد و به کیف پول اضافه شد."
        return topup, "ℹ️ این درخواست قبلاً تایید شده است."

    @staticmethod
    def reject(
        *, topup_id: int, reviewer: str, reason: str = "", platform: str | None = None
    ) -> tuple[TopUp | None, str]:
        """Reject a card top-up without crediting anything.

        Args:
            topup_id: The :class:`TopUp` id.
            reviewer: Id of the rejecting admin.
            reason: Why it was rejected (shown to the user).

        Returns:
            ``(topup, message)``; ``topup`` is ``None`` when it does not exist.
        """
        from apps.adminpanel.auth import AdminAuth
        from apps.core.permissions import default_platform

        scope = str(platform or default_platform())
        topup = TopUp.objects.filter(pk=topup_id, platform=scope).first()
        if topup is None:
            return None, "❌ این درخواست پیدا نشد."
        identity = AdminAuth.resolve(user_id=str(reviewer), platform=scope)
        if not identity.can("payments.manage"):
            return None, "⛔️ شما دسترسی بررسی پرداخت‌ها را ندارید."
        if topup.is_decided:
            # Only a rejected row may claim "rejected" on the channel card —
            # pressing reject on an already-paid request must not rewrite it.
            if topup.status == TopUpStatus.REJECTED:
                TopUpService._edit_channel(topup, approved=False, reviewer=reviewer)
            return topup, f"ℹ️ این درخواست قبلاً {topup.get_status_display()} شده است."

        with transaction.atomic():
            locked = TopUp.objects.select_for_update().get(pk=topup.pk)
            if locked.is_decided:
                return locked, f"ℹ️ این درخواست قبلاً {locked.get_status_display()} شده است."
            if locked.status != TopUpStatus.RECEIPT:
                return locked, "ℹ️ هنوز رسیدی برای این درخواست ثبت نشده است."
            locked.reject(reviewer=reviewer, reason=reason or "توسط مدیر رد شد")
            topup = locked
        TopUpService._edit_channel(topup, approved=False, reviewer=reviewer)
        _notify(
            topup.platform,
            topup.user_id,
            "❌ شارژ کیف پول شما رد شد.\n"
            f"دلیل: {topup.admin_note}\n"
            "اگر فکر می‌کنید اشتباه شده، رسید را دوباره ارسال کنید.",
        )
        from apps.adminpanel.restrictions import record_action

        record_action(
            admin_id=reviewer,
            platform=topup.platform,
            action="topup_rejected",
            target_id=str(topup.pk),
            reason=reason or "رد رسید شارژ کارت به کارت",
            detail={"amount": int(topup.amount), "user_id": str(topup.user_id)},
            notify=True,
        )
        return topup, "❌ درخواست شارژ رد شد."

    # --- reads -----------------------------------------------------------

    @staticmethod
    def recent(user_id: str, platform: str, limit: int = 10) -> list[TopUp]:
        """Return a user's own top-ups, newest first.

        Args:
            user_id: Owner id.
            platform: Platform name.
            limit: Maximum rows.

        Returns:
            The matching :class:`TopUp` rows.
        """
        return list(TopUp.objects.filter(user_id=str(user_id), platform=platform)[:limit])

    @staticmethod
    def as_dict(topup: TopUp) -> dict:
        """Serialise a top-up for the Mini App.

        Args:
            topup: The row to render.

        Returns:
            A JSON-safe dict, including ``payment_url`` for a gateway payment
            the user has not finished yet.
        """
        return {
            "id": topup.pk,
            "amount": topup.amount,
            "method": topup.method,
            "method_label": TopUpMethod(topup.method).label,
            "status": topup.status,
            "status_label": topup.get_status_display(),
            "created_at": topup.created_at.isoformat() if topup.created_at else "",
            "paid_at": topup.paid_at.isoformat() if topup.paid_at else "",
            "has_receipt": bool(topup.receipt_image),
            "note": topup.admin_note if topup.status == TopUpStatus.REJECTED else "",
            "payment_url": (
                topup.start_url
                if topup.method != TopUpMethod.CARD and topup.status == TopUpStatus.PENDING
                else ""
            ),
        }


class PendingTopUp:
    """Remembers the card top-up a user is about to send a receipt for.

    Backed by the database (``PendingTopUpState``) so the receipt upload is
    correctly handled even when it lands on a different gunicorn worker.
    """

    #: How long a pending top-up receipt stays valid (seconds).
    PENDING_TTL_SECONDS = 15 * 60

    @classmethod
    def _expiry(cls):
        return timezone.now() + timezone.timedelta(seconds=cls.PENDING_TTL_SECONDS)

    @classmethod
    def _drop(cls, row: PendingTopUpState) -> None:
        PendingTopUpState.objects.filter(pk=row.pk).delete()

    @classmethod
    def _live(cls, platform: str, user_id: str) -> PendingTopUpState | None:
        row = PendingTopUpState.objects.filter(platform=platform, user_id=str(user_id)).first()
        if row is None:
            return None
        if row.is_expired:
            cls._drop(row)
            return None
        return row

    @classmethod
    def set(cls, platform: str, user_id: str, topup_id: int) -> None:
        """Remember the top-up waiting for its receipt."""
        PendingTopUpState.objects.update_or_create(
            platform=platform,
            user_id=str(user_id),
            defaults={
                "topup_id": int(topup_id),
                "expires_at": cls._expiry(),
            },
        )

    @classmethod
    def get(cls, platform: str, user_id: str) -> int | None:
        """Return the pending top-up id without forgetting it."""
        row = cls._live(platform, user_id)
        return row.topup_id if row else None

    @classmethod
    def pop(cls, platform: str, user_id: str) -> int | None:
        """Return and forget the pending top-up id."""
        row = cls._live(platform, user_id)
        if row is None:
            return None
        topup_id = row.topup_id
        cls._drop(row)
        return topup_id

    @classmethod
    def clear_all(cls) -> None:
        """Forget every pending top-up (tests, shutdown)."""
        PendingTopUpState.objects.all().delete()

    @classmethod
    def reap_expired(cls) -> int:
        """Delete expired pending top-up states."""
        from django.utils import timezone

        rows = list(PendingTopUpState.objects.filter(expires_at__lt=timezone.now()))
        if not rows:
            return 0
        count = len(rows)
        PendingTopUpState.objects.filter(pk__in=[r.pk for r in rows]).delete()
        return count


__all__ = [
    "APPROVE_PREFIX",
    "MAX_TOPUP_AMOUNT",
    "MIN_TOPUP_AMOUNT",
    "PendingTopUp",
    "REJECT_PREFIX",
    "SALES_PAUSED",
    "TopUpError",
    "TopUpService",
    "decision_buttons",
]
