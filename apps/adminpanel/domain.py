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


def _normalize_query(query: str) -> str:
    """Normalize a user lookup query: trim it and drop the leading ``@``.

    Every admin surface (bot panel, WebApp tabs, CRM card) funnels its query
    through this helper so ``" @ali "``, ``"@ali"`` and ``"ali"`` always mean
    the same thing.

    Args:
        query: Raw text as typed.

    Returns:
        The normalized text (``""`` when nothing is left).
    """
    return str(query or "").strip().lstrip("@")


def _user_row(profile, platform: str) -> dict:
    """Serialize a profile into the row shape every user listing returns.

    Args:
        profile: A :class:`apps.users.models.UserProfile`.
        platform: Platform the row is resolved for (roles are per platform).

    Returns:
        ``{user_id, name, username, role, is_banned}``.
    """
    return {
        "user_id": profile.user_id,
        "name": profile.display_name,
        "username": profile.username or "",
        "role": AdminAuth.resolve(user_id=profile.user_id, platform=platform).role,
        "is_banned": bool(profile.is_banned),
    }


class AdminService:
    """Shared administrative operations for Bot and WebApp."""

    # --- user lookup ---

    @staticmethod
    def search_users(*, query: str, platform: str, limit: int = 15) -> list[dict]:
        """Find users by numeric id, username or name.

        The fuzzy tier of the shared lookup rules (:meth:`resolve_profile` is
        the precise one): an all-digit query is an identifier, so it matches an
        exact id or username instead of any row containing those digits; any
        other text matches username or names case-insensitively. Everything is
        scoped to ``platform``.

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

        q = _normalize_query(query)
        if not q:
            return []
        profiles = UserProfile.objects.filter(platform=platform)
        if q.isdigit():
            match = Q(user_id=q) | Q(username__iexact=q)
        else:
            match = (
                Q(user_id__icontains=q)
                | Q(username__icontains=q)
                | Q(first_name__icontains=q)
                | Q(last_name__icontains=q)
            )
        rows = list(profiles.filter(match).order_by("-last_seen_at")[:limit])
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
        return [_user_row(r, platform) for r in rows]

    @staticmethod
    def resolve_profile(*, query: str, platform: str):
        """Find exactly one profile by precise id or username.

        The lookup behind "open this customer": an all-digit query is a user
        id (falling back to a username of the same digits), anything else is a
        case-insensitive username. Used by the CRM card and by the panel — one
        rule, one place, scoped to ``platform``.

        Args:
            query: Raw search text — a Telegram id or ``@username``.
            platform: Platform name.

        Returns:
            The :class:`~apps.users.models.UserProfile`, or ``None`` when
            nothing matches (including an empty query).
        """
        from apps.users.models import UserProfile

        text = _normalize_query(query)
        if not text:
            return None
        if text.isdigit():
            profile = UserProfile.objects.filter(platform=platform, user_id=text).first()
            if profile is not None:
                return profile
        return (
            UserProfile.objects.filter(platform=platform, username__iexact=text)
            .order_by("-last_seen_at")
            .first()
        )

    @staticmethod
    def recent_users(*, platform: str, limit: int = 20) -> list[dict]:
        """List the most recently seen users of ``platform``.

        This is the answer to "show me users" — an empty search is *not* the
        same as "nothing found", so listings that start without a query fall
        back to this instead of :meth:`search_users`.

        Args:
            platform: Platform name.
            limit: Maximum rows returned.

        Returns:
            A list of ``{user_id, name, username, role, is_banned}`` dicts,
            newest first. Empty when the platform has no users yet.
        """
        from apps.users.models import UserProfile

        rows = UserProfile.objects.filter(platform=platform).order_by("-last_seen_at")[:limit]
        return [_user_row(r, platform) for r in rows]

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

    @staticmethod
    def set_special_designation(*, actor: Identity, user_id: str, special: bool, reason: str) -> None:
        """Grant or revoke Special User designation (admin-managed).

        Args:
            actor: The acting identity — needs ``users.manage``.
            user_id: Target user id.
            special: ``True`` to grant, ``False`` to revoke.
            reason: Mandatory audit reason.

        Raises:
            AuthorizationError: When the actor lacks ``users.manage``.
            AdminError: When the reason is empty.
        """
        AdminAuth.authorize(actor, "users.manage")
        if not str(reason or "").strip():
            raise AdminError("دلیل операции الزامی است.")
        
        from apps.users.models import UserProfile
        from django.utils import timezone
        
        profile, _ = UserProfile.objects.get_or_create(
            platform=actor.platform, 
            user_id=str(user_id)
        )
        
        if special:
            # Grant Special User designation
            profile.is_special = True
            # If no expiration is set, set it to 1 year from now
            if not profile.special_expires_at:
                profile.special_expires_at = timezone.now() + timezone.timedelta(days=365)
        else:
            # Revoke Special User designation
            profile.is_special = False
            profile.special_expires_at = None
            # Also revoke Special AI and file access when designation is revoked
            profile.is_special_ai_enabled = False
            profile.special_ai_allowance = 0
            profile.special_ai_expires_at = None
            profile.special_file_expires_at = None
            
        profile.save(update_fields=[
            "is_special", "special_expires_at", 
            "is_special_ai_enabled", "special_ai_allowance",
            "special_ai_expires_at", "special_file_expires_at"
        ])
        
        _audit(
            actor=actor,
            action="special_designation_granted" if special else "special_designation_revoked",
            target_id=user_id,
            reason=reason,
            notify=True,
        )

    @staticmethod
    def set_special_ai(*, actor: Identity, user_id: str, enabled: bool, allowance: int, expires_in_days: int | None = None, reason: str) -> None:
        """Enable or disable Special User AI access and configure allowance.

        Args:
            actor: The acting identity — needs ``users.manage``.
            user_id: Target user id.
            enabled: ``True`` to enable, ``False`` to disable.
            allowance: AI allowance in tokens (must be >= 0).
            expires_in_days: Number of days until AI access expires (None for no expiration).
            reason: Mandatory audit reason.

        Raises:
            AuthorizationError: When the actor lacks ``users.manage``.
            AdminError: When the reason is empty, allowance is negative, or user
                lacks Special User designation (required for Special AI).
        """
        AdminAuth.authorize(actor, "users.manage")
        if not str(reason or "").strip():
            raise AdminError("دلیل العمليات الزامی است.")
        if allowance < 0:
            raise AdminError("معاونت هوش مصنوعی نمی‌تواند منفی باشد.")
        
        from apps.users.models import UserProfile
        from django.utils import timezone
        
        profile = UserProfile.objects.filter(
            platform=actor.platform, 
            user_id=str(user_id)
        ).first()
        
        if not profile:
            raise AdminError("کاربر یافت نشد.")
        
        if enabled and not profile.is_special:
            raise AdminError("برای فعال‌سازی هوش مصنوعی ویژه، کاربر باید یکی از کاربران ویژه باشد.")
        
        if enabled:
            # Enable Special User AI access
            profile.is_special_ai_enabled = True
            profile.special_ai_allowance = allowance
            if expires_in_days is not None:
                profile.special_ai_expires_at = timezone.now() + timezone.timedelta(days=expires_in_days)
            else:
                profile.special_ai_expires_at = None
        else:
            # Disable Special User AI access
            profile.is_special_ai_enabled = False
            profile.special_ai_allowance = 0
            profile.special_ai_expires_at = None
            
        profile.save(update_fields=[
            "is_special_ai_enabled", "special_ai_allowance", "special_ai_expires_at"
        ])
        
        action = "special_ai_granted" if enabled else "special_ai_revoked"
        _audit(
            actor=actor,
            action=action,
            target_id=user_id,
            reason=reason,
            notify=True,
        )

    @staticmethod
    def extend_special_ai(*, actor: Identity, user_id: str, allowance: int, expires_in_days: int | None = None, reason: str) -> None:
        """Extend Special User AI access allowance and/or expiration.

        Args:
            actor: The acting identity — needs ``users.manage``.
            user_id: Target user id.
            allowance: Additional AI allowance in tokens (must be >= 0).
            expires_in_days: Additional days of validity (None to keep current expiration).
            reason: Mandatory audit reason.

        Raises:
            AuthorizationError: When the actor lacks ``users.manage``.
            AdminError: When the reason is empty or allowance is negative.
        """
        AdminAuth.authorize(actor, "users.manage")
        if not str(reason or "").strip():
            raise AdminError("دلیل операции الزامی است.")
        if allowance < 0:
            raise AdminError("افزایش معاونت هوش مصنوعی نمی‌تواند منفی باشد.")
        
        from apps.users.models import UserProfile
        from django.utils import timezone
        
        profile = UserProfile.objects.filter(
            platform=actor.platform, 
            user_id=str(user_id)
        ).first()
        
        if not profile:
            raise AdminError("کاربر یافت نشد.")
        
        if not profile.is_special_ai_enabled:
            raise AdminError("دسترسی هوش مصنوعی کاربر ویژه فعال نیست.")
        
        # Extend allowance
        profile.special_ai_allowance += allowance
        
        # Extend expiration if specified
        if expires_in_days is not None:
            if profile.special_ai_expires_at is None:
                # If no current expiration, set from now
                profile.special_ai_expires_at = timezone.now() + timezone.timedelta(days=expires_in_days)
            else:
                # Extend from current expiration
                profile.special_ai_expires_at += timezone.timedelta(days=expires_in_days)
        
        profile.save(update_fields=["special_ai_allowance", "special_ai_expires_at"])
        
        _audit(
            actor=actor,
            action="special_ai_extended",
            target_id=user_id,
            reason=reason,
            notify=True,
        )

    @staticmethod
    def set_special_file_access(*, actor: Identity, user_id: str, enabled: bool, expires_in_days: int | None = None, reason: str) -> None:
        """Enable or disable Special User elevated file access.

        Args:
            actor: The acting identity — needs ``users.manage``.
            user_id: Target user id.
            enabled: ``True`` to enable, ``False`` to disable.
            expires_in_days: Number of days until file access expires (None for no expiration).
            reason: Mandatory audit reason.

        Raises:
            AuthorizationError: When the actor lacks ``users.manage``.
            AdminError: When the reason is empty or user lacks Special User
                designation (required for elevated file access).
        """
        AdminAuth.authorize(actor, "users.manage")
        if not str(reason or "").strip():
            raise AdminError("دلیل операции الزامی است.")
        
        from apps.users.models import UserProfile
        from django.utils import timezone
        
        profile = UserProfile.objects.filter(
            platform=actor.platform, 
            user_id=str(user_id)
        ).first()
        
        if not profile:
            raise AdminError("کاربر یافت نشد.")
        
        if enabled and not profile.is_special:
            raise AdminError("برای فعال‌سازی دسترسی فایل ارتقایی، کاربر باید یکی از کاربران ویژه باشد.")

        if enabled:
            # Enable Special User file access. None always means revoked, so
            # "no expiry" uses a far-future sentinel (see apps.files.limits).
            from apps.files.limits import no_expiry_sentinel

            if expires_in_days is not None:
                profile.special_file_expires_at = timezone.now() + timezone.timedelta(
                    days=expires_in_days
                )
            else:
                profile.special_file_expires_at = no_expiry_sentinel()
        else:
            # Disable Special User file access
            profile.special_file_expires_at = None

        profile.save(update_fields=["special_file_expires_at"])
        
        action = "special_file_granted" if enabled else "special_file_revoked"
        _audit(
            actor=actor,
            action=action,
            target_id=user_id,
            reason=reason,
            notify=True,
        )

    @staticmethod
    def extend_special_designation(*, actor: Identity, user_id: str, extends_in_days: int, reason: str) -> None:
        """Extend Special User designation expiration.

        Args:
            actor: The acting identity — needs ``users.manage``.
            user_id: Target user id.
            extends_in_days: Number of days to extend (must be > 0).
            reason: Mandatory audit reason.

        Raises:
            AuthorizationError: When the actor lacks ``users.manage``.
            AdminError: When the reason is empty or extension is not positive.
        """
        AdminAuth.authorize(actor, "users.manage")
        if not str(reason or "").strip():
            raise AdminError("دلیل операции الزامی است.")
        if extends_in_days <= 0:
            raise AdminError("משך التمديد يجب أن يكون عدداً موجباً.")
        
        from apps.users.models import UserProfile
        from django.utils import timezone
        
        profile = UserProfile.objects.filter(
            platform=actor.platform, 
            user_id=str(user_id)
        ).first()
        
        if not profile:
            raise AdminError("کاربر یافت نشد.")
        
        if not profile.is_special:
            raise AdminError("کاربر désigner spéciale نیست.")
        
        # Extend expiration
        if profile.special_expires_at is None:
            # If no current expiration, set from now
            profile.special_expires_at = timezone.now() + timezone.timedelta(days=extends_in_days)
        else:
            # Extend from current expiration
            profile.special_expires_at += timezone.timedelta(days=extends_in_days)
        
        profile.save(update_fields=["special_expires_at"])
        
        _audit(
            actor=actor,
            action="special_designation_extended",
            target_id=user_id,
            reason=reason,
            notify=True,
        )

    @staticmethod
    def set_sales(*, actor: Identity, open_: bool, reason: str = "") -> bool:
        """Open or close the global sales window.

        This is the one place that flips the switch: the Telegram
        ``/admin_sales`` command and the WebApp sales control both call it, so
        neither interface can diverge in permission, audit or notification.

        Args:
            actor: The acting identity — must be the configured owner.
            open_: ``True`` to allow purchases again.
            reason: Audit reason; a plain description is used when empty.

        Returns:
            The resulting window state.

        Raises:
            AuthorizationError: When the actor is not the owner.
            AdminError: When the switch cannot be written.
        """
        AdminAuth.authorize(actor, "sales.manage")

        from apps.core import bot_settings

        previous = bot_settings.sales_open()
        try:
            bot_settings.set_sales(open_=bool(open_), updated_by=actor.user_id)
        except Exception as exc:  # pragma: no cover - the store is local JSON
            raise AdminError(f"تغییر وضعیت فروش ممکن نشد: {exc}") from exc
        _audit(
            actor=actor,
            action="sales_opened" if open_ else "sales_closed",
            target_id="sales",
            reason=(str(reason or "").strip() or ("باز کردن فروش" if open_ else "بستن فروش")),
            detail={"open": bool(open_), "previous": previous},
            notify=True,
        )
        return bot_settings.sales_open()

    # --- admin management (owner only) --------------------------------------
    #
    # Adding, removing and re-permissioning admins is the one administrative
    # power nobody but the owner may hold (``admins.manage`` is in
    # ``OWNER_ONLY_ACTIONS``, so a sub-admin can never be granted it either).
    # The Telegram panel and the WebApp both go through these methods, so the
    # authorization, the normalization and the audit row are identical.

    @staticmethod
    def list_admins(*, actor: Identity, platform: str | None = None) -> list[dict]:
        """Return every admin record of a platform.

        Args:
            actor: The acting identity — needs ``admins.manage`` (owner).
            platform: Platform name; defaults to the actor's platform.

        Returns:
            Rows of ``{user_id, name, username, role, is_main, is_active,
            permissions, added_by}``, owner first.

        Raises:
            AuthorizationError: When the actor is not the owner.
        """
        AdminAuth.authorize(actor, "admins.manage")
        from .services import AdminService as Records

        name = platform or actor.platform
        return [_admin_row(admin, name) for admin in Records.list_admins(platform=name)]

    @staticmethod
    def get_admin_detail(*, actor: Identity, user_id: str, platform: str | None = None) -> dict:
        """Return the detail row for one admin.

        Args:
            actor: The acting identity — needs ``admins.manage`` (owner).
            user_id: The admin to look up.
            platform: Platform name; defaults to the actor's platform.

        Returns:
            The admin row (same shape as :meth:`list_admins` rows).

        Raises:
            AuthorizationError: When the actor is not the owner.
            AdminError: When the admin does not exist.
        """
        AdminAuth.authorize(actor, "admins.manage")
        from .services import AdminService as Records

        name = platform or actor.platform
        admin = Records.get(user_id, name)
        if admin is None:
            raise AdminError("مدیر پیدا نشد.")
        return _admin_row(admin, name)

    @staticmethod
    def add_admin(
        *,
        actor: Identity,
        user_id: str,
        permissions: object = "",
        reason: str = "",
    ) -> dict:
        """Add an existing user as a sub-admin (or re-activate a removed one).

        Args:
            actor: The acting identity — needs ``admins.manage`` (owner).
            user_id: Numeric id of an existing user of this platform.
            permissions: Permission keys (list or comma string).
            reason: Optional audit reason.

        Returns:
            The stored admin row (same shape as :meth:`list_admins` rows).

        Raises:
            AuthorizationError: When the actor is not the owner.
            AdminError: When the id is the main admin, already an admin, or
                unknown to the platform.
        """
        AdminAuth.authorize(actor, "admins.manage")
        from .services import AdminService as Records

        target = str(user_id or "").strip()
        if not target:
            raise AdminError("شناسه کاربر الزامی است.")
        admin = Records.add_sub_admin(
            user_id=target,
            added_by=actor.user_id,
            permissions=permissions,
            platform=actor.platform,
        )
        _audit(
            actor=actor,
            action="admin_added",
            target_id=admin.user_id,
            reason=(str(reason or "").strip() or "افزودن مدیر"),
            detail={"permissions": list(admin.permissions or [])},
            notify=True,
        )
        return _admin_row(admin, actor.platform)

    @staticmethod
    def remove_admin(*, actor: Identity, user_id: str, reason: str = "") -> dict:
        """Deactivate a sub-admin (the main admin can never be removed).

        Args:
            actor: The acting identity — needs ``admins.manage`` (owner).
            user_id: Admin to remove.
            reason: Optional audit reason.

        Returns:
            The stored admin row after deactivation.

        Raises:
            AuthorizationError: When the actor is not the owner.
            AdminError: When the target is the main admin or not an admin.
        """
        AdminAuth.authorize(actor, "admins.manage")
        from .services import AdminService as Records

        target = str(user_id or "").strip()
        if not target:
            raise AdminError("شناسه کاربر الزامی است.")
        if not Records.remove_admin(user_id=target, platform=actor.platform):
            raise AdminError("مدیر پیدا نشد.")
        row = Records.get(target, actor.platform)
        if row is None:
            # ``get`` only returns active rows; keep a truthful payload for a
            # record we just deactivated.
            from .models import AdminUser

            row = AdminUser.objects.filter(user_id=target, platform=actor.platform).first()
        _audit(
            actor=actor,
            action="admin_removed",
            target_id=target,
            reason=(str(reason or "").strip() or "حذف مدیر"),
            notify=True,
        )
        return _admin_row(row, actor.platform) if row is not None else {"user_id": target}

    @staticmethod
    def set_admin_permissions(
        *,
        actor: Identity,
        user_id: str,
        permissions: object,
        reason: str = "",
    ) -> list[str]:
        """Replace a sub-admin's permission list.

        Args:
            actor: The acting identity — needs ``admins.manage`` (owner).
            user_id: Admin whose permissions change.
            permissions: New permission keys (list or comma string).
            reason: Optional audit reason.

        Returns:
            The effective granular permission list.

        Raises:
            AuthorizationError: When the actor is not the owner.
            AdminError: When the admin does not exist.
        """
        AdminAuth.authorize(actor, "admins.manage")
        from .services import AdminService as Records

        target = str(user_id or "").strip()
        if not target:
            raise AdminError("شناسه کاربر الزامی است.")
        stored = Records.set_permissions(
            user_id=target, permissions=permissions, platform=actor.platform
        )
        from .permissions import effective_admin_permissions

        updated = Records.get(target, actor.platform)
        effective = sorted(effective_admin_permissions(updated)) if updated else stored
        _audit(
            actor=actor,
            action="admin_perms",
            target_id=target,
            reason=(str(reason or "").strip() or "تغییر دسترسی مدیر"),
            detail={"permissions": list(stored)},
            notify=True,
        )
        return effective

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
    """Number of users with a valid subscription (active, never expired).

    Rows without an ``expires_at`` never expire (``Subscription.is_valid``
    counts them), so they are included here too — otherwise the dashboard
    premium count and the subscription service disagree.
    """
    from django.db.models import Q
    from django.utils import timezone

    from apps.subscriptions.models import Subscription

    now = timezone.now()
    return (
        Subscription.objects.filter(platform=platform, is_active=True)
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        .count()
    )


def _plan_title(user_id: str, platform: str) -> str:
    """Title of the user's active plan, or ``""``."""
    from apps.subscriptions.services import SubscriptionService

    sub = SubscriptionService.current(user_id=user_id, platform=platform)
    return sub.plan.title if sub is not None and sub.plan else ""


def _iso(moment) -> str:
    """ISO-format a datetime, or ``""`` when it is ``None``."""
    return moment.isoformat() if moment is not None else ""


def _admin_row(admin, platform: str) -> dict:
    """Serialize one :class:`~apps.adminpanel.models.AdminUser` for a UI.

    The profile lookup only decorates the row (display name / ``@username``)
    so an admin without a stored profile still renders by id.

    Args:
        admin: The admin record.
        platform: Platform used for the cosmetic profile lookup.

    Returns:
        A plain dict shared by the Telegram panel and the WebApp.
    """
    from apps.users.models import UserProfile

    from .permissions import effective_admin_permissions

    profile = UserProfile.objects.filter(platform=platform, user_id=str(admin.user_id)).first()
    return {
        "user_id": str(admin.user_id),
        "name": (profile.display_name if profile else ""),
        "username": ((profile.username or "") if profile else ""),
        "role": admin.get_role_display(),
        "is_main": bool(getattr(admin, "is_main", False)),
        "is_active": bool(admin.is_active),
        "permissions": sorted(effective_admin_permissions(admin)),
        "added_by": str(admin.added_by or ""),
    }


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
    from apps.adminpanel.restrictions import record_action

    record_action(
        admin_id=actor.user_id,
        platform=actor.platform,
        action=action,
        target_id=str(target_id),
        reason=reason,
        detail=detail or {},
        notify=notify,
    )


# Imported late to keep the module import graph shallow.
from django.db.models import Q  # noqa: E402

__all__ = [
    "AdminError",
    "AdminService",
    "StatsSnapshot",
    "UserSnapshot",
]
