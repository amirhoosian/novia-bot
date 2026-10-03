"""Bale Wallet payment service.

Bale Wallet is the **only** supported payment method. The service owns the
whole flow: create invoice → validate ``pre_checkout_query`` → activate on
``successful_payment``, plus transaction inquiries for reconciliation.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
from datetime import timedelta
from typing import Any

from django.db.models import Sum
from django.utils import timezone

from apps.core.permissions import default_platform

from .models import InvoiceStatus, Payment, PaymentLog

logger = logging.getLogger(__name__)

#: Public sandbox token from the Bale docs — behaves like a real token but moves no money.
SANDBOX_PROVIDER_TOKEN = "WALLET-TEST-1111111111111111"


class PaymentError(Exception):
    """Raised when a payment operation cannot be completed."""


class PaymentNotReady(Exception):
    """Raised when payment keys are missing (the caller must degrade gracefully)."""


def provider_token() -> str:
    """Return the configured Bale wallet provider token.

    Returns:
        The real token, or the sandbox token when ``PAYMENT_SANDBOX`` is on and no
        real token is configured.

    Raises:
        PaymentNotReady: When no token is available at all.
    """
    real = os.getenv("BALE_PROVIDER_TOKEN", "").strip()
    if real:
        return real
    if os.getenv("PAYMENT_SANDBOX", "true").strip().lower() in {"1", "true", "yes", "on"}:
        return SANDBOX_PROVIDER_TOKEN
    raise PaymentNotReady("BALE_PROVIDER_TOKEN is not configured")


def is_ready() -> bool:
    """Return whether a real (non-sandbox-only) provider token is configured."""
    return bool(os.getenv("BALE_PROVIDER_TOKEN", "").strip())


def currency() -> str:
    """Return the payment currency code (defaults to ``IRR``)."""
    return os.getenv("PAYMENT_CURRENCY", "IRR").strip() or "IRR"


def _connector() -> Any:
    """Build a Bale connector (imported lazily so tests can patch it).

    Returns:
        A :class:`apps.platforms.bale.BaleConnector` instance.
    """
    from apps.platforms.bale import BaleConnector

    return BaleConnector()


def build_payload(plan_code: str, user_id: str) -> str:
    """Build the unique invoice payload (≤128 bytes) for a plan purchase.

    Args:
        plan_code: Plan machine code.
        user_id: Buyer platform id.

    Returns:
        A compact ``sub:<plan>:<user>:<nonce>`` payload string.
    """
    nonce = secrets.token_hex(6)
    return f"sub:{plan_code}:{user_id}:{nonce}"[:128]


def parse_payload(payload: str) -> dict[str, str]:
    """Parse an invoice payload produced by :func:`build_payload`.

    Args:
        payload: The payload string echoed back by Bale.

    Returns:
        Mapping with ``kind``, ``plan_code`` and ``user_id`` (empty on failure).
    """
    parts = (payload or "").split(":")
    if len(parts) < 3 or parts[0] != "sub":
        return {}
    return {"kind": parts[0], "plan_code": parts[1], "user_id": parts[2]}


class BalePaymentService:
    """High-level operations for Bale Wallet payments."""

    @staticmethod
    def create_invoice(
        *,
        user_id: str,
        plan_code: str,
        title: str,
        description: str,
        amount: int,
        platform: str | None = None,
        discount_amount: int = 0,
        discount_code: str = "",
    ) -> Payment:
        """Create a pending :class:`Payment` row (no API call yet).

        Args:
            user_id: Buyer platform id.
            plan_code: Plan machine code.
            title: Invoice title (≤32 chars).
            description: Invoice description (≤255 chars).
            amount: Amount to charge, in IRR.
            platform: Platform name.
            discount_amount: How much was discounted (audit only).
            discount_code: Promotion code applied at quote time (consumed
                when the invoice pays).

        Returns:
            The created :class:`Payment`.
        """
        platform = platform or default_platform()
        return Payment.objects.create(
            platform=platform,
            user_id=str(user_id),
            plan_code=plan_code,
            title=title[:32],
            description=description[:255],
            payload=build_payload(plan_code, str(user_id)),
            amount=int(amount),
            currency=currency(),
            discount_amount=int(discount_amount),
            discount_code=str(discount_code or "")[:50],
            is_sandbox=not is_ready(),
        )

    @staticmethod
    def sendInvoice(  # noqa: N802 - mirrors the Bale API method name
        payment: Payment, *, chat_id: str, connector: Any | None = None
    ) -> dict:
        """Send the invoice to the user through the Bale API.

        Args:
            payment: The pending payment row.
            chat_id: Target chat id.
            connector: Optional connector (injected in tests).

        Returns:
            The API result payload.
        """
        token = provider_token()
        conn = connector or _connector()
        result = conn.send_invoice(
            chat_id=str(chat_id),
            title=payment.title,
            description=payment.description,
            payload=payment.payload,
            provider_token=token,
            prices=[{"label": payment.title, "amount": int(payment.amount)}],
        )
        PaymentLog.objects.create(
            payment=payment,
            event="invoice_sent",
            detail={"chat_id": str(chat_id), "sandbox": payment.is_sandbox},
        )
        logger.info("Invoice %s sent to %s", payment.payload, chat_id)
        return result

    @staticmethod
    def answerPreCheckoutQuery(  # noqa: N802 - mirrors the Bale API method name
        *,
        pre_checkout_query_id: str,
        invoice_payload: str,
        total_amount: int,
        ok: bool | None = None,
        error_message: str = "",
        connector: Any | None = None,
    ) -> bool:
        """Validate a pre-checkout query and answer it (Bale allows 10 seconds).

        The invoice is approved only when it exists, is still pending, and the
        amount matches the stored total.

        Args:
            pre_checkout_query_id: Id from the update.
            invoice_payload: Payload of the invoice being paid.
            total_amount: Amount Bale is about to charge.
            ok: Force the answer (``True`` approve, ``False`` reject).
            error_message: Reason shown to the user when rejecting.
            connector: Optional connector (injected in tests).

        Returns:
            ``True`` when the query was approved.
        """
        conn = connector or _connector()
        payment = Payment.objects.filter(payload=invoice_payload).first()
        approved = bool(ok) if ok is not None else False
        reason = error_message

        if ok is None:
            if payment is None:
                reason = "صورتحساب پیدا نشد. لطفاً دوباره /subscribe را بزنید."
            elif payment.status != InvoiceStatus.PENDING:
                reason = "این صورتحساب قبلاً پرداخت یا لغو شده است."
            elif int(total_amount) != int(payment.amount):
                reason = "مبلغ پرداختی با مبلغ صورتحساب مطابقت ندارد."
            else:
                approved = True

        conn.answer_pre_checkout_query(
            pre_checkout_query_id=pre_checkout_query_id,
            ok=approved,
            error_message="" if approved else reason,
        )
        PaymentLog.objects.create(
            payment=payment,
            event="pre_checkout",
            detail={
                "approved": approved,
                "total_amount": int(total_amount),
                "payload": invoice_payload,
            },
        )
        return approved

    @staticmethod
    def successful_payment(
        update: dict[str, Any], *, connector: Any | None = None
    ) -> tuple[Payment | None, dict[str, Any]]:
        """Handle a ``successful_payment`` update: verify, log and return the payment.

        Args:
            update: The raw ``successful_payment`` object from Bale.
            connector: Unused (kept for signature symmetry / future verification).

        Returns:
            A ``(payment, activation_payload)`` tuple; ``payment`` is ``None``
            when the payload is unknown. ``activation_payload`` carries
            ``duplicate``, ``user_id`` and ``plan_code``.

        Raises:
            PaymentError: If the charged amount differs from the invoice amount.
        """
        invoice_payload = str(update.get("invoice_payload", ""))
        total_amount = int(update.get("total_amount", 0) or 0)
        charge_id = str(update.get("telegram_payment_charge_id", "") or "")
        transaction_id = str(update.get("provider_payment_charge_id", "") or "")

        payment = Payment.objects.filter(payload=invoice_payload).first()
        if payment is None:
            PaymentLog.objects.create(
                payment=None, event="successful_payment_unknown", detail=update
            )
            logger.warning("Unknown invoice payload: %s", invoice_payload)
            return None, {}

        if payment.is_paid:
            PaymentLog.objects.create(
                payment=payment, event="successful_payment_duplicate", detail=update
            )
            return payment, {"duplicate": True, "user_id": payment.user_id}

        if int(total_amount) != int(payment.amount):
            PaymentLog.objects.create(
                payment=payment, event="successful_payment_amount_mismatch", detail=update
            )
            payment.status = InvoiceStatus.FAILED
            payment.save(update_fields=["status", "updated_at"])
            raise PaymentError("مبلغ پرداختی با صورتحساب مطابقت ندارد.")

        payment.mark_paid(transaction_id=transaction_id or charge_id, charge_id=charge_id)
        PaymentLog.objects.create(payment=payment, event="successful_payment", detail=update)
        return payment, {
            "duplicate": False,
            "user_id": payment.user_id,
            "plan_code": payment.plan_code,
            "amount": payment.amount,
        }

    @staticmethod
    def inquireTransaction(  # noqa: N802 - mirrors the Bale API method name
        transaction_id: str, *, connector: Any | None = None
    ) -> dict:
        """Ask Bale about a transaction and sync our local state with the answer.

        Args:
            transaction_id: The provider transaction id.
            connector: Optional connector (injected in tests).

        Returns:
            The transaction payload as returned by Bale.
        """
        conn = connector or _connector()
        data = conn.inquire_transaction(transaction_id)
        status = str(data.get("status", "")).lower()
        payment = Payment.objects.filter(transaction_id=str(transaction_id)).first()
        if payment is not None and status == "paid" and not payment.is_paid:
            payment.mark_paid(transaction_id=str(transaction_id))
            PaymentLog.objects.create(payment=payment, event="inquiry_paid", detail=data)
        elif payment is not None and status in {"failed", "rejected"}:
            payment.status = InvoiceStatus.FAILED
            payment.save(update_fields=["status", "updated_at"])
        return data

    @staticmethod
    def pending_for(user_id: str, platform: str | None = None) -> Payment | None:
        """Return the user's latest pending invoice (if any)."""
        platform = platform or default_platform()
        return (
            Payment.objects.filter(
                user_id=str(user_id), platform=platform, status=InvoiceStatus.PENDING
            )
            .order_by("-created_at")
            .first()
        )

    @staticmethod
    def history(user_id: str, platform: str | None = None, limit: int = 10) -> list[Payment]:
        """Return the user's most recent payments (newest first)."""
        platform = platform or default_platform()
        return list(
            Payment.objects.filter(user_id=str(user_id), platform=platform).order_by("-created_at")[
                :limit
            ]
        )

    @staticmethod
    def dump(update: dict) -> str:
        """Return a compact JSON representation of an update (for logs)."""
        return json.dumps(update, ensure_ascii=False)[:2000]

    @staticmethod
    def stats() -> dict[str, int]:
        """Return payment statistics for the admin panel.

        Returns:
            Mapping with total invoices, paid/pending counts and revenue.
        """
        paid_qs = Payment.objects.filter(status=InvoiceStatus.PAID)
        return {
            "payments": Payment.objects.count(),
            "paid": paid_qs.count(),
            "pending": Payment.objects.filter(status=InvoiceStatus.PENDING).count(),
            "revenue": paid_qs.aggregate(t=Sum("amount"))["t"] or 0,
        }

    @staticmethod
    def expire_stale(days: int = 7) -> int:
        """Mark pending invoices older than ``days`` as expired.

        Args:
            days: Age threshold in days.

        Returns:
            Number of invoices expired.
        """
        cutoff = timezone.now() - timedelta(days=days)
        return Payment.objects.filter(status=InvoiceStatus.PENDING, created_at__lt=cutoff).update(
            status=InvoiceStatus.EXPIRED
        )
