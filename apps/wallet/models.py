"""Wallet and wallet-transaction models.

Users are addressed by ``(platform, user_id)`` — the same convention used by the
chat app — so no dependency on ``accounts.User`` is required.
"""

from __future__ import annotations

from django.db import models
from django.utils import timezone


class TransactionType(models.TextChoices):
    """Direction/kind of a wallet movement."""

    DEPOSIT = "deposit", "واریز"
    WITHDRAW = "withdraw", "برداشت"
    PAYMENT = "payment", "پرداخت"
    REFUND = "refund", "بازگشت وجه"
    ADJUST = "adjust", "اصلاح دستی"


class Wallet(models.Model):
    """A per-platform user wallet holding a single currency balance."""

    user_id = models.CharField(max_length=191, db_index=True)
    platform = models.CharField(max_length=50, db_index=True, default="bale")
    balance = models.BigIntegerField(default=0)
    currency = models.CharField(max_length=10, default="IRR")
    updated_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "wallets"
        ordering = ("-updated_at",)
        unique_together = (("user_id", "platform"),)
        indexes = [models.Index(fields=["user_id", "platform"])]

    def __str__(self) -> str:
        return f"{self.platform}:{self.user_id} = {self.balance} {self.currency}"

    @property
    def formatted_balance(self) -> str:
        """Balance rendered with Persian thousands separators."""
        return f"{self.balance:,} {self.currency}"


class WalletTransaction(models.Model):
    """An immutable audit record of one wallet movement."""

    wallet = models.ForeignKey(
        Wallet, on_delete=models.CASCADE, related_name="transactions", db_index=True
    )
    amount = models.BigIntegerField()
    balance_after = models.BigIntegerField(default=0)
    type = models.CharField(
        max_length=20, choices=TransactionType.choices, default=TransactionType.ADJUST
    )
    description = models.CharField(max_length=255, blank=True)
    performed_by = models.CharField(max_length=191, blank=True, default="system")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "wallet_transactions"
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["wallet", "-created_at"]),
            models.Index(fields=["type"]),
        ]

    def __str__(self) -> str:
        return f"{self.get_type_display()} {self.amount} ({self.wallet_id})"
