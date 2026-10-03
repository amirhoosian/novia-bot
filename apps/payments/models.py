"""Payment models: invoices issued to users and their final state."""

from __future__ import annotations

from django.db import models
from django.utils import timezone


class InvoiceStatus(models.TextChoices):
    """Lifecycle of a Bale-wallet invoice."""

    PENDING = "pending", "در انتظار پرداخت"
    PAID = "paid", "پرداخت شده"
    FAILED = "failed", "ناموفق"
    REFUNDED = "refunded", "بازگشت وجه"
    EXPIRED = "expired", "منقضی"


class Payment(models.Model):
    """One invoice sent to a user for a specific plan."""

    platform = models.CharField(max_length=50, default="bale")
    user_id = models.CharField(max_length=191, db_index=True)
    plan_code = models.CharField(max_length=50, db_index=True)
    title = models.CharField(max_length=32, default="اشتراک")
    description = models.CharField(max_length=255, blank=True)
    #: Bot-defined payload echoed back by Bale in ``successful_payment``.
    payload = models.CharField(max_length=128, unique=True)
    amount = models.BigIntegerField(default=0)
    currency = models.CharField(max_length=10, default="IRR")
    status = models.CharField(
        max_length=20, choices=InvoiceStatus.choices, default=InvoiceStatus.PENDING
    )
    transaction_id = models.CharField(max_length=128, blank=True)
    charge_id = models.CharField(max_length=128, blank=True)
    discount_amount = models.BigIntegerField(default=0)
    #: Promotion code applied at quote time (consumed once the invoice pays).
    discount_code = models.CharField(max_length=50, blank=True, default="")
    is_sandbox = models.BooleanField(default=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "payments"
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["user_id", "status"]),
            models.Index(fields=["plan_code"]),
        ]

    def __str__(self) -> str:
        return f"{self.user_id} {self.plan_code} {self.amount} {self.status}"

    @property
    def is_paid(self) -> bool:
        """Whether the invoice reached the paid state."""
        return self.status == InvoiceStatus.PAID

    def mark_paid(self, *, transaction_id: str = "", charge_id: str = "") -> None:
        """Mark the invoice as paid.

        Args:
            transaction_id: Provider transaction id (for ``inquireTransaction``).
            charge_id: Telegram-compatible payment charge id.
        """
        self.status = InvoiceStatus.PAID
        if transaction_id:
            self.transaction_id = str(transaction_id)
        if charge_id:
            self.charge_id = str(charge_id)
        self.paid_at = timezone.now()
        self.save(update_fields=["status", "transaction_id", "charge_id", "paid_at", "updated_at"])


class PaymentLog(models.Model):
    """Audit trail of every webhook event related to a payment."""

    payment = models.ForeignKey(
        Payment, on_delete=models.CASCADE, related_name="logs", null=True, blank=True
    )
    event = models.CharField(max_length=50)
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "payment_logs"
        ordering = ("-created_at",)

    def __str__(self) -> str:
        return f"{self.event} ({self.payment_id})"


class CardInfo(models.Model):
    """The card number users should transfer to.

    There is only ever one active card; the admin can rotate it at any time
    without touching the code.
    """

    card_number = models.CharField(max_length=32)
    card_holder = models.CharField(max_length=128)
    bank_name = models.CharField(max_length=64, blank=True)
    is_active = models.BooleanField(default=True)
    #: Daily cap on card top-ups in rials (``0`` = no limit).
    daily_limit = models.BigIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.CharField(max_length=191, blank=True)

    class Meta:
        db_table = "card_infos"
        ordering = ("-is_active", "-updated_at")

    def __str__(self) -> str:
        return f"{self.bank_name} {self.card_number}"

    @classmethod
    def active(cls) -> CardInfo | None:
        """Return the card users are told to pay into, if configured."""
        return cls.objects.filter(is_active=True).order_by("-updated_at").first()


class PaymentRequestStatus(models.TextChoices):
    """Lifecycle of a manual card payment."""

    PENDING = "pending", "در انتظار تایید"
    APPROVED = "approved", "تایید شده"
    REJECTED = "rejected", "رد شده"


class PaymentRequest(models.Model):
    """A user's card-to-card payment waiting for admin approval."""

    user_id = models.CharField(max_length=191, db_index=True)
    platform = models.CharField(max_length=50, default="telegram", db_index=True)
    username = models.CharField(max_length=128, blank=True)
    plan = models.ForeignKey(
        "subscriptions.Plan", on_delete=models.PROTECT, related_name="payment_requests"
    )
    amount = models.BigIntegerField(default=0)
    currency = models.CharField(max_length=10, default="IRR")
    #: Promotion code applied at quote time (consumed once approved).
    discount_code = models.CharField(max_length=50, blank=True, default="")
    receipt_image = models.ImageField(upload_to="receipts/", blank=True, null=True)
    status = models.CharField(
        max_length=20,
        choices=PaymentRequestStatus.choices,
        default=PaymentRequestStatus.PENDING,
        db_index=True,
    )
    admin_note = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.CharField(max_length=191, blank=True)

    class Meta:
        db_table = "payment_requests"
        ordering = ("-created_at",)
        indexes = [models.Index(fields=["status", "-created_at"])]

    def __str__(self) -> str:
        return f"#{self.pk} {self.user_id} {self.amount} {self.status}"

    @property
    def is_pending(self) -> bool:
        """Whether the request still waits for a decision."""
        return self.status == PaymentRequestStatus.PENDING

    def approve(self, *, reviewer: str = "", note: str = "") -> None:
        """Mark the request as approved.

        Args:
            reviewer: Id of the approving admin.
            note: Optional note stored with the decision.
        """
        self.status = PaymentRequestStatus.APPROVED
        self.reviewed_by = str(reviewer)
        self.admin_note = note[:500]
        self.reviewed_at = timezone.now()
        self.save(update_fields=["status", "reviewed_by", "admin_note", "reviewed_at"])

    def reject(self, *, reviewer: str = "", reason: str = "") -> None:
        """Mark the request as rejected.

        Args:
            reviewer: Id of the rejecting admin.
            reason: Why it was rejected (shown to the user).
        """
        self.status = PaymentRequestStatus.REJECTED
        self.reviewed_by = str(reviewer)
        self.admin_note = reason[:500]
        self.reviewed_at = timezone.now()
        self.save(update_fields=["status", "reviewed_by", "admin_note", "reviewed_at"])


class TopUpStatus(models.TextChoices):
    """Lifecycle of a wallet top-up."""

    #: Gateway round trip started, the user has not paid yet.
    PENDING = "pending", "در انتظار پرداخت"
    #: Card-to-card receipt uploaded, waiting for an admin decision.
    RECEIPT = "receipt", "در انتظار تایید مدیر"
    #: Money is in the wallet (verified gateway or approved receipt).
    PAID = "paid", "پرداخت شده"
    #: Admin refused the receipt.
    REJECTED = "rejected", "رد شده"
    #: The user abandoned a gateway payment.
    EXPIRED = "expired", "منقضی"


class TopUpMethod(models.TextChoices):
    """How the top-up is being paid for."""

    ZARINPAL = "zarinpal", "زرین‌پال"
    IDPAY = "idpay", "آیدی‌پی"
    CARD = "card", "کارت به کارت"


class TopUp(models.Model):
    """A wallet top-up: online gateway payment or card-to-card receipt.

    The row is the single source of truth for the whole flow. A gateway
    payment is credited by the **server** after the gateway's own
    verification call — never on the client's word — while a card-to-card
    receipt is credited only when an admin presses ``[✅ تایید]``. Crediting
    is guarded by :attr:`is_paid`, so a webhook that arrives twice credits
    the wallet once.
    """

    platform = models.CharField(max_length=50, default="telegram", db_index=True)
    user_id = models.CharField(max_length=191, db_index=True)
    username = models.CharField(max_length=128, blank=True)
    #: Amount in rials — the same unit as ``Plan.price`` and ``Wallet.balance``.
    amount = models.BigIntegerField(default=0)
    currency = models.CharField(max_length=10, default="IRR")
    method = models.CharField(max_length=20, choices=TopUpMethod.choices, default=TopUpMethod.CARD)
    status = models.CharField(
        max_length=20,
        choices=TopUpStatus.choices,
        default=TopUpStatus.PENDING,
        db_index=True,
    )
    #: Gateway reference: ZarinPal ``authority`` / IDPay payment ``id``.
    authority = models.CharField(max_length=64, blank=True, db_index=True)
    #: Where the user is sent to pay (empty for card-to-card).
    start_url = models.CharField(max_length=512, blank=True)
    #: Gateway's own id for the settled payment (``ref_id`` / ``track_id``).
    gateway_ref = models.CharField(max_length=64, blank=True)
    receipt_image = models.ImageField(upload_to="topups/", blank=True, null=True)
    admin_note = models.CharField(max_length=500, blank=True)
    reviewed_by = models.CharField(max_length=191, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    #: Log-channel message carrying the inline approval card (``""`` when
    #: the channel is off or the card was never posted).
    channel_message_id = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "topups"
        ordering = ("-created_at",)
        indexes = [models.Index(fields=["platform", "user_id", "-created_at"])]

    def __str__(self) -> str:
        return f"#{self.pk} {self.user_id} {self.amount} {self.method} {self.status}"

    @property
    def is_paid(self) -> bool:
        """Whether the money has already been credited."""
        return self.status == TopUpStatus.PAID

    @property
    def is_decided(self) -> bool:
        """Whether no further admin decision is possible."""
        return self.status in {
            TopUpStatus.PAID,
            TopUpStatus.REJECTED,
            TopUpStatus.EXPIRED,
        }

    def approve(self, *, reviewer: str = "", note: str = "") -> None:
        """Mark the top-up as paid (admin decision or gateway verification).

        Args:
            reviewer: Id of the admin, or ``system`` for a gateway.
            note: Optional note stored with the decision.
        """
        self.status = TopUpStatus.PAID
        self.reviewed_by = str(reviewer)
        self.admin_note = note[:500]
        self.reviewed_at = timezone.now()
        self.paid_at = timezone.now()
        self.save(update_fields=["status", "reviewed_by", "admin_note", "reviewed_at", "paid_at"])

    def reject(self, *, reviewer: str = "", reason: str = "") -> None:
        """Mark the top-up as rejected.

        Args:
            reviewer: Id of the rejecting admin.
            reason: Why it was rejected (shown to the user).
        """
        self.status = TopUpStatus.REJECTED
        self.reviewed_by = str(reviewer)
        self.admin_note = reason[:500]
        self.reviewed_at = timezone.now()
        self.save(update_fields=["status", "reviewed_by", "admin_note", "reviewed_at"])
