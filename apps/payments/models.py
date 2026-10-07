"""Payment models: invoices issued to users and their final state."""

from __future__ import annotations

from django.db import models
from django.utils import timezone

from .exceptions import PurchasePaymentError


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


class Product(models.Model):
    """A top-level sales catalog item with an independent toggle."""

    code = models.SlugField(max_length=50, unique=True, db_index=True)
    title = models.CharField(max_length=128)
    description = models.CharField(max_length=500, blank=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "products"
        ordering = ("sort_order", "id")

    def __str__(self) -> str:
        return f"{self.title} ({self.code})"


class PaymentMethod(models.Model):
    """A configurable sales channel (out of the box: card-to-card / online gateway)."""

    METHOD_TYPES = (
        ("card_to_card", "کارت به کارت"),
        ("online_gateway", "درگاه آنلاین"),
    )

    name = models.CharField(max_length=64, db_index=True)
    type = models.CharField(max_length=20, choices=METHOD_TYPES, db_index=True)
    is_enabled = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    config = models.JSONField(default=dict, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    updated_by = models.CharField(max_length=191, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "payment_methods"
        ordering = ("sort_order", "id")

    def __str__(self) -> str:
        return f"{self.name} ({self.get_type_display()})"

    @property
    def active_cards(self):  # pragma: no cover - convenience only
        """Return the enabled cards of this method, ordered for display."""
        return self.cards.filter(is_active=True).order_by("sort_order", "id")


class Card(models.Model):
    """One enabled card belonging to a Card-to-Card payment method."""

    payment_method = models.ForeignKey(
        PaymentMethod,
        on_delete=models.CASCADE,
        related_name="cards",
        db_index=True,
    )
    label = models.CharField(max_length=128, blank=True)
    card_number = models.CharField(max_length=32, default="")
    card_holder = models.CharField(max_length=128)
    bank_name = models.CharField(max_length=64, blank=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    #: Daily cap on card top-ups in rials (``0`` = no limit).
    daily_limit = models.BigIntegerField(default=0)
    metadata = models.JSONField(default=dict, blank=True)
    updated_by = models.CharField(max_length=191, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "cards"
        ordering = ("sort_order", "id")
        indexes = [
            models.Index(fields=["payment_method", "is_active"]),
            models.Index(fields=["is_active"]),
        ]

    def __str__(self) -> str:
        return f"{self.label or self.card_holder} (@#{self.payment_method_id})"


class Gateway(models.Model):
    """An online payment gateway with its own config and runtime status."""

    PROVIDERS = (
        ("zarinpal", "زرین‌پال"),
        ("idpay", "آیدی‌پی"),
    )
    STATUSES = (
        ("offline", "خاموش"),
        ("online", "فعال"),
        ("unknown", "نامشخص"),
    )

    name = models.CharField(max_length=40, db_index=True)
    provider = models.CharField(max_length=20, choices=PROVIDERS)
    is_enabled = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    #: Credentials + operational config (server-side only). Never exposed to the browser.
    config = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=STATUSES, default="offline")
    updated_by = models.CharField(max_length=191, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "gateways"
        ordering = ("sort_order", "id")

    def __str__(self) -> str:
        return f"{self.name} ({self.provider})"


class OrderStatus(models.TextChoices):
    PENDING = "pending", "در انتظار"
    COMPLETED = "completed", "تکمیل شده"
    REJECTED = "rejected", "رد شده"
    FAILED = "failed", "ناموفق"
    EXPIRED = "expired", "منقضی"
    CANCELLED = "cancelled", "لغو شده"


class Order(models.Model):
    """The customer's intent to buy a product/plan through a payment method."""

    user_id = models.CharField(max_length=191, db_index=True)
    platform = models.CharField(max_length=50, default="telegram", db_index=True)
    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="orders",
        db_index=True,
    )
    plan = models.ForeignKey(
        "subscriptions.Plan",
        on_delete=models.PROTECT,
        related_name="orders",
        null=True,
        blank=True,
        db_index=True,
    )
    payment_method = models.ForeignKey(
        PaymentMethod,
        on_delete=models.PROTECT,
        related_name="orders",
        null=True,
        blank=True,
        db_index=True,
    )
    amount = models.BigIntegerField(default=0)
    currency = models.CharField(max_length=10, default="IRR")
    status = models.CharField(
        max_length=20,
        choices=OrderStatus.choices,
        default=OrderStatus.PENDING,
        db_index=True,
    )
    idempotency_key = models.CharField(max_length=128, unique=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "orders"
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["product"]),
            models.Index(fields=["user_id", "status"]),
        ]

    def __str__(self) -> str:
        return f"#{self.pk} {self.user_id} {self.amount} {self.get_status_display()}"


class PaymentStatus(models.TextChoices):
    PENDING = "pending", "در انتظار"
    AWAITING_RECEIPT = "awaiting_receipt", "صورت‌پرداختی ثبت شد، در انتظار رسید"
    UNDER_REVIEW = "under_review", "در حال بررسی مدیر"
    APPROVED = "approved", "تایید شده"
    REJECTED = "rejected", "رد شده"
    FAILED = "failed", "ناموفق"
    EXPIRED = "expired", "منقضی"
    CANCELLED = "cancelled", "لغو شده"


class PurchasePayment(models.Model):
    """The deterministic money state of one order.

    States
    ------
    PENDING              -> order created; the customer has not paid yet.
    AWAITING_RECEIPT     -> card-to-card transfer done; receipt not uploaded.
    UNDER_REVIEW         -> receipt uploaded; admin decision pending.
    APPROVED             -> money credited / receipt approved. Final for the
                            order, but a replayed webhook is dismissed by the
                            idempotency key.
    REJECTED             -> receipt rejected. The customer can re-submit a
                            fresh receipt without corrupting the order.
    FAILED               -> verification failed (wrong amount, gateway error).
    EXPIRED              -> the timed window for a pending/awaiting-receipt
                            payment ended.
    CANCELLED            -> customer or admin cancelled before success.

    ``idempotency_key`` is unique per purchase and is the only durable key
    that duplicate callbacks/clicks may carry: two events with the same key
    are the same event, no matter how many times they arrive.
    """

    order = models.ForeignKey(
        Order, on_delete=models.PROTECT, related_name="payments", db_index=True
    )
    user_id = models.CharField(max_length=191, db_index=True)
    platform = models.CharField(max_length=50, default="telegram", db_index=True)
    amount = models.BigIntegerField(default=0)
    currency = models.CharField(max_length=10, default="IRR")
    payment_method = models.ForeignKey(
        PaymentMethod,
        on_delete=models.PROTECT,
        related_name="payments",
        null=True,
        blank=True,
        db_index=True,
    )
    status = models.CharField(
        max_length=20,
        choices=PaymentStatus.choices,
        default=PaymentStatus.PENDING,
        db_index=True,
    )
    # Provider/native reference: card tracking code, gateway authority or Bale
    # invoice ``charge_id``. Stored so a replayed callback can be dismissed.
    payment_ref = models.CharField(max_length=128, blank=True)
    receipt_image = models.ImageField(upload_to="receipts/", blank=True, null=True)
    admin_note = models.CharField(max_length=500, blank=True)
    reviewed_by = models.CharField(max_length=191, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    expired_at = models.DateTimeField(null=True, blank=True)
    idempotency_key = models.CharField(max_length=128, unique=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "purchase_payments"
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["user_id", "status"], name="idx_pp_user_status"),
            models.Index(fields=["order_id"], name="idx_purchase_payments_order"),
            models.Index(fields=["idempotency_key"], name="idx_purchase_payments_key"),
        ]

    def __str__(self) -> str:
        return f"#{self.pk} {self.user_id} {self.amount} {self.get_status_display()}"

    # ------------------------------------------------------------------
    # Guards (server-side; the browser never reaches these)
    # ------------------------------------------------------------------

    @property
    def is_pending(self) -> bool:
        return self.status == PaymentStatus.PENDING

    @property
    def is_awaiting_receipt(self) -> bool:
        return self.status == PaymentStatus.AWAITING_RECEIPT

    @property
    def is_under_review(self) -> bool:
        return self.status == PaymentStatus.UNDER_REVIEW

    @property
    def is_approved(self) -> bool:
        return self.status == PaymentStatus.APPROVED

    @property
    def is_rejected(self) -> bool:
        return self.status == PaymentStatus.REJECTED

    @property
    def is_terminal(self) -> bool:
        return self.status in {
            PaymentStatus.APPROVED,
            PaymentStatus.REJECTED,
            PaymentStatus.FAILED,
            PaymentStatus.EXPIRED,
            PaymentStatus.CANCELLED,
        }

    @property
    def is_payable(self) -> bool:
        "A payment the customer may still act on."
        return self.status in {
            PaymentStatus.PENDING,
            PaymentStatus.AWAITING_RECEIPT,
            PaymentStatus.UNDER_REVIEW,
        }

    # ------------------------------------------------------------------
    # Transitions
    # ------------------------------------------------------------------

    def approve(self, *, reviewer: str = "", note: str = "") -> None:
        """Approve a payment awaiting review.

        Raises :class:`PurchasePaymentError` when the row is not in a
        reviewable state, when it is already decided, or when it belongs
        to another order — so a double-tap on the approve button can
        never approve twice.
        """
        from .exceptions import PurchasePaymentError

        if not self.is_awaiting_receipt:
            raise PurchasePaymentError(
                f"نمی‌توان این پرداختی را تایید کرد (وضعیت فعلی: {self.get_status_display()})."
            )
        self.status = PaymentStatus.APPROVED
        self.reviewed_by = str(reviewer)
        self.admin_note = str(note or "")[:500]
        self.reviewed_at = timezone.now()
        self.paid_at = timezone.now()
        self.save(
            update_fields=[
                "status",
                "reviewed_by",
                "admin_note",
                "reviewed_at",
                "paid_at",
                "updated_at",
            ]
        )

    def reject(self, *, reviewer: str = "", reason: str = "") -> None:
        """Reject a payment awaiting review.

        A rejected payment stays rejected: the customer may re-submit a
        fresh receipt (which starts a new :class:`PurchasePayment` row),
        but this row can never be changed.
        """
        from .exceptions import PurchasePaymentError

        if not self.is_awaiting_receipt:
            raise PurchasePaymentError(
                f"نمی‌توان این پرداختی را رد کرد (وضعیت فعلی: {self.get_status_display()})."
            )
        self.status = PaymentStatus.REJECTED
        self.reviewed_by = str(reviewer)
        self.admin_note = str(reason or "")[:500]
        self.reviewed_at = timezone.now()
        self.save(
            update_fields=[
                "status",
                "reviewed_by",
                "admin_note",
                "reviewed_at",
                "updated_at",
            ]
        )

    def fail(self, *, reviewer: str = "", note: str = "") -> None:
        """Mark a pending/awaiting-receipt payment as failed (wrong amount, ...)."""
        from .exceptions import PurchasePaymentError

        if self.status not in {PaymentStatus.PENDING, PaymentStatus.AWAITING_RECEIPT}:
            raise PurchasePaymentError(
                f"نمی‌توان وضعیت را به 'ناموفق' تغییر داد (وضعیت فعلی: {self.get_status_display()})."
            )
        self.status = PaymentStatus.FAILED
        self.admin_note = str(note or "")[:500]
        self.reviewed_at = timezone.now()
        self.save(update_fields=["status", "admin_note", "reviewed_at", "updated_at"])

    def expire(self) -> None:
        """Mark a pending/awaiting-receipt payment as expired (timeout)."""
        if self.status not in {PaymentStatus.PENDING, PaymentStatus.AWAITING_RECEIPT}:
            raise PurchasePaymentError(
                f"نمی‌توان وضعیت را به 'منقضی' تغییر داد (وضعیت فعلی: {self.get_status_display()})."
            )
        self.status = PaymentStatus.EXPIRED
        self.expired_at = timezone.now()
        self.save(update_fields=["status", "expired_at", "updated_at"])

    def cancel(self, *, reviewer: str = "", note: str = "") -> None:
        """Cancel a pending/awaiting/review payment."""
        if self.status not in {
            PaymentStatus.PENDING,
            PaymentStatus.AWAITING_RECEIPT,
            PaymentStatus.UNDER_REVIEW,
        }:
            raise PurchasePaymentError(
                f"نمی‌توان وضعیت را به 'لغو شده' تغییر داد (وضعیت فعلی: {self.get_status_display()})."
            )
        self.status = PaymentStatus.CANCELLED
        self.admin_note = str(note or "")[:500]
        self.reviewed_at = timezone.now()
        self.save(update_fields=["status", "admin_note", "reviewed_at", "updated_at"])


class PendingTopUpState(models.Model):
    """DB-backed pending card-to-card top-up receipt association.

    One row per (platform, user_id) remembers the TopUp row waiting for its
    receipt. This replaces the process-local ``PendingTopUp._store`` so the
    receipt upload is correctly handled even when it lands on a different
    gunicorn worker.
    """

    platform = models.CharField(max_length=50, db_index=True)
    user_id = models.CharField(max_length=191, db_index=True)
    topup = models.OneToOneField(
        "TopUp",
        on_delete=models.CASCADE,
        related_name="pending_receipt_state",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        db_table = "pending_topup_states"
        unique_together = (("platform", "user_id"),)
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["platform", "user_id", "expires_at"]),
        ]

    def __str__(self) -> str:
        return f"PendingTopUp({self.platform}:{self.user_id} → #{self.topup_id})"

    @property
    def is_expired(self) -> bool:
        return self.expires_at <= timezone.now()


class PendingPlanState(models.Model):
    """DB-backed pending plan purchase state.

    Replaces the process-local ``PendingPlan._store`` so the coupon/plan
    association survives worker switches.
    """

    platform = models.CharField(max_length=50, db_index=True)
    user_id = models.CharField(max_length=191, db_index=True)
    plan_code = models.CharField(max_length=50)
    discount_code = models.CharField(max_length=50, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        db_table = "pending_plan_states"
        unique_together = (("platform", "user_id"),)
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["platform", "user_id", "expires_at"]),
        ]

    def __str__(self) -> str:
        return f"PendingPlan({self.platform}:{self.user_id} → {self.plan_code})"

    @property
    def is_expired(self) -> bool:
        return self.expires_at <= timezone.now()
