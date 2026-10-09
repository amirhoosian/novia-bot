"""Shared administrative domain services.

Every administrative mutation performed by the Telegram bot or the WebApp
goes through this module, so both interfaces execute exactly the same logic
and produce the same audit records.

Rules enforced here:

* the caller must pass a resolved :class:`Identity`; authorization happens in
  :mod:`apps.adminpanel.auth` before any service method runs;
* every mutation writes an :class:`AdminAuditLog` row;
* every meaningful mutation notifies the owner;
* money always goes through :class:`apps.wallet.services.WalletService`,
  never through a direct field write.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from .auth import AdminAuth, Identity

logger = logging.getLogger(__name__)


class AdminError(Exception):
    """Raised when an administrative operation cannot be completed."""


@dataclass(frozen=True)
class UserSnapshot:
    """Everything an authorized Admin may see about one user.

    Attributes:
        user_id: Platform user id.
        platform: Platform name.
        name: Display name (empty when unknown).
        username: Telegram username (empty when unset).
        role: Effective role (``owner``/``admin``/``special``/``free``).
        is_banned: Whether the account is blocked.
        balance: Current wallet balance in rials.
        total_paid: Total approved payments in rials.
        purchase_count: Number of approved purchases.
        tx_count: Number of wallet transactions.
        file_count: Number of processed files.
        first_seen_at: ISO date the profile was first seen, or ``""``.
        last_seen_at: ISO date the profile was last seen, or ``""``.
        subscription: Active plan title, or ``""``.
    """

    user_id: str
    platform: str
    name: str
    username: str
    role: str
    is_banned: bool
    balance: int
    total_paid: int
    purchase_count: int
    tx_count: int
    file_count: int
    first_seen_at: str
    last_seen_at: str
    subscription: str


@dataclass(frozen=True)
class StatsSnapshot:
    """Headline operational numbers for the admin dashboard."""

    total_users: int
    active_24h: int
    new_week: int
    banned: int
    premium: int
    balance_total: int
    tx_total: int
    payments_approved: int
    revenue: int
    files_total: int


class AdminService:
    """Shared administrative operations for Bot and WebApp."""

    # --- user lookup ---

    @staticmethod
    def search_users(*, query: str, platform: str, limit: int = 15) -> list[dict]:
        """Find users by numeric id, username or name.

        Args:
            query: Raw search text — a Telegram id, ``@username``, a bare
                username or a first/last name fragment.
            platform: Platform name.
            limit: Maximum rows returned.

        Returns:
            A list of ``{user_id, name, username, role, is_banned}`` dicts,
            newest first. Empty when nothing matches.
        """
        from apps.users.models import UserProfile

        q = (query or "").strip().lstrip("@")
        if not q:
            return []
        rows = list(
            UserProfile.objects.filter(
                Q(user_id__icontains=q)
                | Q(username__icontains=q)
                | Q(first_name__icontains=q)
                | Q(last_name__icontains=q)
            ).order_by("-last_seen_at")[:limit]
        )
        if not rows and q.isdigit():
            # The user exists in the wallet/payment ledger but never sent a
            # message — worth surfacing rather than returning nothing.
            from apps.wallet.models import Wallet

            if Wallet.objects.filter(user_id=q, platform=platform).exists():
                return [
                    {
                        "user_id": q,
                        "name": "",
                        "username": "",
                        "role": "free",
                        "is_banned": False,
                    }
                ]
        return [
            {
                "user_id": r.user_id,
                "name": r.display_name,
                "username": r.username or "",
                "role": AdminAuth.resolve(user_id=r.user_id, platform=platform).role,
                "is_banned": bool(r.is_banned),
            }
            for r in rows
        ]

    @staticmethod
    def snapshot(*, user_id: str, platform: str) -> UserSnapshot:
        """Build the management view of one user.

        Args:
            user_id: Platform user id.
            platform: Platform name.

        Returns:
            The :class:`UserSnapshot`; missing profiles are reported with
            empty identity fields rather than invented.

        Raises:
            AdminError: When the user is completely unknown.
        """
        from apps.payments.models import PaymentRequest, PaymentRequestStatus
        from apps.users.models import UserProfile
        from apps.wallet.models import Wallet, WalletTransaction
        from apps.wallet.services import WalletService

        uid = str(user_id)
        profile = UserProfile.objects.filter(platform=platform, user_id=uid).first()
        identity = AdminAuth.resolve(user_id=uid, platform=platform)

        wallet = Wallet.objects.filter(platform=platform, user_id=uid).first()
        balance = WalletService.balance_of(user_id=uid, platform=platform if wallet else None)
        tx_count = WalletTransaction.objects.filter(wallet=wallet).count() if wallet else 0

        payments = PaymentRequest.objects.filter(platform=platform, user_id=uid)
        approved = payments.filter(status=PaymentRequestStatus.APPROVED)

        if profile is None and wallet is None and not payments.exists():
            raise AdminError(f"کاربری با شناسه «{uid}» پیدا نشد.")

        return UserSnapshot(
            user_id=uid,
            platform=platform,
            name=(profile.display_name if profile else ""),
            username=(profile.username or "" if profile else ""),
            role=identity.role,
            is_banned=bool(profile and profile.is_banned),
            balance=balance,
            total_paid=int(sum(p.amount for p in approved)),
            purchase_count=approved.count(),
            tx_count=tx_count,
            file_count=_file_count(uid, platform),
            first_seen_at=_iso(profile.first_seen_at if profile else None),
            last_seen_at=_iso(profile.last_seen_at if profile else None),
            subscription=_plan_title(uid, platform),
        )

    # --- mutations (each authorized + audited) ---

    @staticmethod
    def adjust_balance(
        *,
        actor: Identity,
        user_id: str,
        amount: int,
        reason: str,
    ) -> int:
        """Apply a signed balance adjustment.

        Args:
            actor: The acting identity — needs ``wallet.adjust``.
            user_id: Target user id.
            amount: Signed amount in rials (may be negative).
            reason: Mandatory audit reason.

        Returns:
            The resulting balance.

        Raises:
            AuthorizationError: When the actor lacks ``wallet.adjust``.
            AdminError: When the amount is zero or would go negative.
        """
        AdminAuth.authorize(actor, "wallet.adjust")
        if not str(reason or "").strip():
            raise AdminError("دلیل عملیات الزامی است.")
        if int(amount) == 0:
            raise AdminError("مبلغ نمی‌تواند صفر باشد.")

        from apps.wallet.services import WalletError, WalletService

        try:
            txn = WalletService.adjust(
                user_id=user_id,
                amount=amount,
                platform=actor.platform,
                description=reason,
                performed_by=actor.user_id,
            )
        except WalletError as exc:
            raise AdminError(str(exc)) from exc

        _audit(
            actor=actor,
            action="wallet_adjusted",
            target_id=user_id,
            reason=reason,
            detail={"amount": int(amount), "balance_after": int(txn.balance_after)},
            notify=True,
        )
        return int(txn.balance_after)

    @staticmethod
    def set_ban(*, actor: Identity, user_id: str, banned: bool, reason: str) -> None:
        """Block or unblock a user.

        Args:
            actor: The acting identity — needs ``users.manage``.
            user_id: Target user id.
            banned: ``True`` to block, ``False`` to unblock.
            reason: Mandatory audit reason.

        Raises:
            AuthorizationError: When the actor lacks ``users.manage``.
            AdminError: When the reason is empty.
        """
        AdminAuth.authorize(actor, "users.manage")
        if not str(reason or "").strip():
            raise AdminError("دلیل عملیات الزامی است.")

        from apps.users.models import UserProfile

        profile, _ = UserProfile.objects.get_or_create(
            platform=actor.platform, user_id=str(user_id), defaults={"role": "free"}
        )
        profile.is_banned = bool(banned)
        profile.save(update_fields=["is_banned"])

        _audit(
            actor=actor,
            action="user_banned" if banned else "user_unbanned",
            target_id=user_id,
            reason=reason,
            notify=True,
        )

    @staticmethod
    def set_special(*, actor: Identity, user_id: str, special: bool, reason: str) -> None:
        """Grant or revoke special (premium) status by activating the free plan.

        Args:
            actor: The acting identity — needs ``users.manage``.
            user_id: Target user id.
            special: ``True`` to grant, ``False`` to revoke.
            reason: Mandatory audit reason.

        Raises:
            AuthorizationError: When the actor lacks ``users.manage``.
            AdminError: When the reason is empty or no plan is available.
        """
        AdminAuth.authorize(actor, "users.manage")
        if not str(reason or "").strip():
            raise AdminError("دلیل عملیات الزامی است.")

        from apps.subscriptions.services import (
            SubscriptionError,
            SubscriptionService,
        )

        try:
            if special:
                SubscriptionService.grant_free(user_id=user_id, platform=actor.platform)
            else:
                SubscriptionService.cancel(user_id=user_id, platform=actor.platform)
        except SubscriptionError as exc:
            raise AdminError(str(exc)) from exc

        _audit(
            actor=actor,
            action="special_granted" if special else "special_revoked",
            target_id=user_id,
            reason=reason,
            notify=True,
        )

    # --- reports ---

    @staticmethod
    def stats(*, platform: str) -> StatsSnapshot:
        """Build the headline operational report.

        Args:
            platform: Platform name.

        Returns:
            The :class:`StatsSnapshot` with real database counts.
        """
        from django.db.models import Sum
        from django.utils import timezone

        from apps.payments.models import PaymentRequest, PaymentRequestStatus
        from apps.users.models import UserProfile
        from apps.wallet.models import Wallet, WalletTransaction

        now = timezone.now()
        day_ago = now - timezone.timedelta(hours=24)
        week_ago = now - timezone.timedelta(days=7)

        approved = PaymentRequest.objects.filter(
            platform=platform, status=PaymentRequestStatus.APPROVED
        )
        return StatsSnapshot(
            total_users=UserProfile.objects.filter(platform=platform).count(),
            active_24h=UserProfile.objects.filter(
                platform=platform, last_seen_at__gte=day_ago
            ).count(),
            new_week=UserProfile.objects.filter(
                platform=platform, first_seen_at__gte=week_ago
            ).count(),
            banned=UserProfile.objects.filter(platform=platform, is_banned=True).count(),
            premium=_active_subscription_count(platform),
            balance_total=int(
                Wallet.objects.filter(platform=platform).aggregate(t=Sum("balance"))["t"] or 0
            ),
            tx_total=WalletTransaction.objects.filter(wallet__platform=platform).count(),
            payments_approved=approved.count(),
            revenue=int(approved.aggregate(t=Sum("amount"))["t"] or 0),
            files_total=_file_count_total(platform),
        )

    @staticmethod
    def top_tools(*, platform: str, limit: int = 5) -> list[tuple[str, int]]:
        """The most-used file tools across all users.

        Args:
            platform: Platform name.
            limit: Maximum rows.

        Returns:
            ``[(action_id, count), …]`` newest activity first.
        """
        from django.db.models import Count

        from apps.files.models import UploadedFile

        rows = (
            UploadedFile.objects.filter(platform=platform)
            .exclude(action="")
            .values("action")
            .annotate(n=Count("id"))
            .order_by("-n")[:limit]
        )
        return [(str(r["action"]), int(r["n"])) for r in rows]


# --- module helpers --------------------------------------------------------


def _file_count(user_id: str, platform: str) -> int:
    """Number of files this user has processed."""
    from apps.files.models import UploadedFile

    return UploadedFile.objects.filter(platform=platform, user_id=str(user_id)).count()


def _file_count_total(platform: str) -> int:
    """Number of files processed across all users."""
    from apps.files.models import UploadedFile

    return UploadedFile.objects.filter(platform=platform).count()


def _active_subscription_count(platform: str) -> int:
    """Number of users with a valid subscription (active, unexpired)."""
    from django.utils import timezone

    from apps.subscriptions.models import Subscription

    now = timezone.now()
    return Subscription.objects.filter(
        platform=platform, is_active=True, expires_at__gt=now
    ).count()


def _plan_title(user_id: str, platform: str) -> str:
    """Title of the user's active plan, or ``""``."""
    from apps.subscriptions.services import SubscriptionService

    sub = SubscriptionService.current(user_id=user_id, platform=platform)
    return sub.plan.title if sub is not None and sub.plan else ""


def _iso(moment) -> str:
    """ISO-format a datetime, or ``""`` when it is ``None``."""
    return moment.isoformat() if moment is not None else ""


def _audit(
    *,
    actor: Identity,
    action: str,
    target_id: str,
    reason: str,
    detail: dict | None = None,
    notify: bool = False,
) -> None:
    """Write one audit row and optionally notify the owner.

    Args:
        actor: The acting identity.
        action: Action id.
        target_id: Affected user id.
        reason: Mandatory reason.
        detail: Extra metadata.
        notify: Whether to alert the owner.
    """
    from apps.adminpanel.restrictions import audit, notify_owner

    try:
        audit(
            admin_id=actor.user_id,
            platform=actor.platform,
            action=action,
            target_id=str(target_id),
            reason=reason,
            detail=detail or {},
        )
    except Exception:  # pragma: no cover - audit must not lose the mutation
        logger.exception("Audit write failed for %s on %s", action, target_id)

    if notify:
        try:
            notify_owner(
                actor.platform,
                admin_name=str(actor.user_id),
                kind=action,
                target=str(target_id),
                reason=reason,
            )
        except Exception:  # pragma: no cover - an alert failure is cosmetic
            logger.exception("Owner notification failed for %s", action)


# Imported late to keep the module import graph shallow.
from django.db.models import Q  # noqa: E402

__all__ = [
    "AdminError",
    "AdminService",
    "StatsSnapshot",
    "UserSnapshot",
]
