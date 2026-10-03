"""Business logic for wallets and wallet transactions.

All balance mutations go through :class:`WalletService` so that the wallet row
and its audit trail are always updated inside a single DB transaction.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.core.permissions import default_platform

from .models import TransactionType, Wallet, WalletTransaction


class WalletError(Exception):
    """Raised when a wallet operation cannot be completed."""


class WalletService:
    """Stateless service for wallet operations."""

    @staticmethod
    def get_wallet(*, user_id: str, platform: str | None = None) -> Wallet:
        """Return (creating if needed) the wallet of a user.

        Args:
            user_id: Platform user id.
            platform: Platform name (defaults to ``bale``).

        Returns:
            The user's :class:`Wallet`.
        """
        platform = platform or default_platform()
        wallet, _ = Wallet.objects.get_or_create(
            user_id=str(user_id), platform=platform, defaults={"currency": "IRR"}
        )
        return wallet

    @staticmethod
    def balance_of(*, user_id: str, platform: str | None = None) -> int:
        """Return the current balance, creating an empty wallet if needed."""
        platform = platform or default_platform()
        return WalletService.get_wallet(user_id=user_id, platform=platform).balance

    @staticmethod
    @transaction.atomic
    def _apply(
        *,
        wallet: Wallet,
        amount: int,
        txn_type: str,
        description: str,
        performed_by: str,
    ) -> WalletTransaction:
        """Apply a signed amount to a wallet and record the movement.

        Args:
            wallet: The target wallet (row-locked inside the transaction).
            amount: Signed amount; positive credits, negative debits.
            txn_type: One of :class:`TransactionType`.
            description: Human readable description.
            performed_by: Who performed the operation (user id or ``system``).

        Returns:
            The created :class:`WalletTransaction`.

        Raises:
            WalletError: If the resulting balance would be negative.
        """
        locked = Wallet.objects.select_for_update().get(pk=wallet.pk)
        new_balance = locked.balance + int(amount)
        if new_balance < 0:
            raise WalletError(f"موجودی کافی نیست. موجودی فعلی: {locked.balance:,}")
        locked.balance = new_balance
        locked.updated_at = timezone.now()
        locked.save(update_fields=["balance", "updated_at"])
        return WalletTransaction.objects.create(
            wallet=locked,
            amount=int(amount),
            balance_after=new_balance,
            type=txn_type,
            description=description[:255],
            performed_by=str(performed_by)[:191],
        )

    @staticmethod
    def deposit(
        *,
        user_id: str,
        amount: int | str,
        platform: str | None = None,
        description: str = "واریز",
        performed_by: str = "system",
    ) -> WalletTransaction:
        """Credit a wallet.

        Args:
            user_id: Platform user id.
            amount: Positive amount to add.
            platform: Platform name.
            description: Audit description.
            performed_by: Who performed the operation.

        Returns:
            The created :class:`WalletTransaction`.

        Raises:
            WalletError: If ``amount`` is not a positive number.
        """
        platform = platform or default_platform()
        value = WalletService._to_amount(amount, allow_negative=False)
        wallet = WalletService.get_wallet(user_id=user_id, platform=platform)
        transaction_row = WalletService._apply(
            wallet=wallet,
            amount=value,
            txn_type=TransactionType.DEPOSIT,
            description=description,
            performed_by=performed_by,
        )
        from apps.logs.models import EventLog
        from apps.logs.services import EventLogService

        EventLogService.record(
            event=EventLog.WALLET_CREDIT,
            summary=("{who} — شارژ کیف پول " + f"{int(value):,} ریال ({str(description)[:60]})"),
            user_id=str(user_id),
            platform=platform,
            detail={
                "amount": int(value),
                "description": str(description)[:255],
                "performed_by": str(performed_by),
            },
            ref_kind="wallet_txn",
            ref_id=str(transaction_row.pk),
        )
        return transaction_row

    @staticmethod
    def withdraw(
        *,
        user_id: str,
        amount: int | str,
        platform: str | None = None,
        description: str = "برداشت",
        performed_by: str = "system",
    ) -> WalletTransaction:
        """Debit a wallet, refusing to go below zero.

        Args:
            user_id: Platform user id.
            amount: Positive amount to subtract.
            platform: Platform name.
            description: Audit description.
            performed_by: Who performed the operation.

        Returns:
            The created :class:`WalletTransaction`.

        Raises:
            WalletError: If the amount is invalid or the balance is insufficient.
        """
        platform = platform or default_platform()
        value = -WalletService._to_amount(amount, allow_negative=False)
        wallet = WalletService.get_wallet(user_id=user_id, platform=platform)
        return WalletService._apply(
            wallet=wallet,
            amount=value,
            txn_type=TransactionType.WITHDRAW,
            description=description,
            performed_by=performed_by,
        )

    @staticmethod
    def adjust(
        *,
        user_id: str,
        amount: int | str,
        platform: str | None = None,
        description: str = "اصلاح دستی توسط مدیر",
        performed_by: str = "system",
    ) -> WalletTransaction:
        """Apply a signed manual adjustment (admin operation).

        Args:
            user_id: Platform user id.
            amount: Signed amount (may be negative).
            platform: Platform name.
            description: Audit description.
            performed_by: Admin user id.

        Returns:
            The created :class:`WalletTransaction`.
        """
        platform = platform or default_platform()
        value = WalletService._to_amount(amount, allow_negative=True, allow_zero=True)
        wallet = WalletService.get_wallet(user_id=user_id, platform=platform)
        return WalletService._apply(
            wallet=wallet,
            amount=value,
            txn_type=TransactionType.ADJUST,
            description=description,
            performed_by=performed_by,
        )

    @staticmethod
    def _to_amount(
        amount: int | str | Decimal, *, allow_negative: bool, allow_zero: bool = False
    ) -> int:
        """Validate and normalise a user-supplied amount.

        Args:
            amount: Raw amount (int, str or Decimal).
            allow_negative: Whether negative values are accepted.
            allow_zero: Whether zero is accepted.

        Returns:
            The amount as an ``int``.

        Raises:
            WalletError: If the value is not a valid amount.
        """
        try:
            value = int(Decimal(str(amount).strip().replace(",", "")))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise WalletError("مبلغ نامعتبر است.") from exc
        if not allow_negative and value < 0:
            raise WalletError("مبلغ نمی‌تواند منفی باشد.")
        if not allow_zero and value == 0:
            raise WalletError("مبلغ باید بزرگ‌تر از صفر باشد.")
        return value

    @staticmethod
    def history(
        *, user_id: str, platform: str | None = None, limit: int = 10
    ) -> list[WalletTransaction]:
        """Return the most recent wallet transactions (newest first).

        Args:
            user_id: Platform user id.
            platform: Platform name.
            limit: Maximum number of rows.

        Returns:
            A list of :class:`WalletTransaction` (empty when the user has no wallet).
        """
        platform = platform or default_platform()
        wallet = Wallet.objects.filter(user_id=str(user_id), platform=platform).first()
        if wallet is None:
            return []
        return list(
            WalletTransaction.objects.filter(wallet=wallet).order_by("-created_at", "-id")[:limit]
        )

    @staticmethod
    def stats() -> dict[str, int]:
        """Return aggregate wallet statistics for the admin panel.

        Returns:
            Mapping with wallet count, total balance and transaction count.
        """
        return {
            "wallets": Wallet.objects.count(),
            "total_balance": Wallet.objects.aggregate(t=Sum("balance"))["t"] or 0,
            "transactions": WalletTransaction.objects.count(),
        }
