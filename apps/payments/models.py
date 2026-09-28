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
