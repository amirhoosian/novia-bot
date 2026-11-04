"""Business logic for the in-bot admin panel.

Rules enforced here:

* the configured main admin always has full power;
* sub-admins receive the operational defaults, subject to owner overrides;
* *critical* actions (see :class:`apps.adminpanel.models.CriticalAction`) are
  queued as :class:`~apps.adminpanel.models.PendingApproval` and only executed
  after the main admin presses ``[✅ تایید]``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from django.db import transaction

from apps.core.permissions import (
    ALL_PERMISSIONS,
    default_platform,
    is_main_admin,
    main_admin_id,
)

from .auth import ADMIN_PERMISSIONS, OWNER_ONLY_ACTIONS
from .domain import AdminError
from .models import AdminRole, AdminUser, ApprovalStatus, CriticalAction, PendingApproval
from .permissions import (
    ADMIN_ONLY,
    OWNER_ONLY_LEGACY,
    apply_default_permissions,
    permission_overrides_for,
)

logger = logging.getLogger(__name__)

#: callback_data prefix used by the inline approval buttons.
APPROVAL_PREFIX = "appr"


def normalize_permissions(raw: Any) -> list[str]:
    """Normalise a permission input into a clean list of keys.

    Both vocabularies of the permission model are accepted: the legacy flat
    keys (``stats``, ``wallet`` …) and the granular keys the rest of the
    system checks (``users.view``, ``wallet.adjust`` …), so granting a
    granular key no longer silently stores nothing. Unknown keys are dropped
    and an owner-only key is never stored on a sub-admin — the owner holds
    every permission through their identity, not through a row.

    Args:
        raw: List, comma/space separated string or ``None``.

    Returns:
        Sorted list of known permission keys.
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        text = raw.replace("،", ",").replace(";", ",")
        items = [p.strip() for p in text.replace(" ", ",").split(",")]
    elif isinstance(raw, (list, tuple, set)):
        items = [str(p).strip() for p in raw]
    else:
        items = [str(raw).strip()]
    known = set(ALL_PERMISSIONS) | set(ADMIN_PERMISSIONS)
    forbidden = OWNER_ONLY_ACTIONS | OWNER_ONLY_LEGACY
    return sorted({p for p in items if p in known and p not in forbidden})


def _has_permission_selection(raw: Any) -> bool:
    """Whether an admin-add request contains a non-empty permission choice."""
    if raw is None:
        return False
    if isinstance(raw, str):
        return raw.strip() not in {"", "-"}
    if isinstance(raw, (list, tuple, set)):
        return bool(raw)
    return True


class AdminService:
    """Stateless service for admin records and the permission hierarchy."""

    # --- records ---

    @staticmethod
    def ensure_main_admin(platform: str | None = None) -> AdminUser:
        """Create the main admin record if it is missing (idempotent).

        Args:
            platform: Platform name.

        Returns:
            The main :class:`AdminUser`.
        """
        platform = platform or default_platform()
        admin, _ = AdminUser.objects.get_or_create(
            user_id=main_admin_id(platform),
            platform=platform,
            defaults={"role": AdminRole.MAIN, "permissions": list(ALL_PERMISSIONS)},
        )
        if admin.role != AdminRole.MAIN or not admin.is_active:
            admin.role = AdminRole.MAIN
            admin.is_active = True
            admin.permissions = list(ALL_PERMISSIONS)
            admin.save(update_fields=["role", "is_active", "permissions", "updated_at"])
        return admin

    @staticmethod
    def get(user_id: str, platform: str | None = None) -> AdminUser | None:
        """Return the admin record for a user, or ``None``."""
        name = (platform or default_platform()).strip().lower()
        return AdminUser.objects.filter(user_id=str(user_id), platform=name, is_active=True).first()

    @staticmethod
    def is_admin(user_id: str, platform: str | None = None) -> bool:
        """Return whether the user is an active admin (main or sub).

        Args:
            user_id: Caller id.
            platform: Platform name; defaults to the active platform.

        Returns:
            ``True`` for the main admin of that platform or a sub-admin record.
        """
        name = (platform or default_platform()).strip().lower()
        if is_main_admin(user_id, name):
            return True
        return AdminService.get(user_id, name) is not None

    @staticmethod
    def has_permission(user_id: str, permission: str, platform: str | None = None) -> bool:
        """Return whether a user may perform ``permission``.

        Args:
            user_id: Caller id.
            permission: Permission key.
            platform: Platform name; defaults to the active platform.

        Returns:
            ``True`` when allowed.
        """
        name = (platform or default_platform()).strip().lower()
        if is_main_admin(user_id, name):
            return True
        record = AdminService.get(user_id, name)
        return bool(record and record.has_permission(permission))

    @staticmethod
    def list_admins(platform: str | None = None) -> list[AdminUser]:
        """Return all active admins (main first)."""
        platform = platform or default_platform()
        platform = platform or default_platform()
        return list(
            AdminUser.objects.filter(platform=platform, is_active=True).order_by(
                "role", "-created_at"
            )
        )

    @staticmethod
    def add_sub_admin(
        *,
        user_id: str,
        added_by: str,
        permissions: Any = "",
        platform: str | None = None,
    ) -> AdminUser:
        """Add (or re-activate) a sub-admin.

        Args:
            user_id: New admin numeric id.
            added_by: Who is adding them.
            permissions: Permission keys (list or string).
            platform: Platform name.

        Returns:
            The created/updated :class:`AdminUser`.

        Raises:
            AdminError: If the id is the main admin or already an *active*
                admin. A previously removed (deactivated) admin is
                re-activated with the new permissions instead.
        """
        platform = platform or default_platform()
        if is_main_admin(user_id, platform):
            raise AdminError("این شناسه مدیر اصلی است.")
        key = str(user_id)
        normalized = normalize_permissions(permissions)
        existing = AdminUser.objects.filter(user_id=key, platform=platform).first()
        if existing is not None:
            if existing.is_active:
                raise AdminError("این کاربر از قبل مدیر است.")
        if _has_permission_selection(permissions) and not normalized:
            raise AdminError("دسترسی‌های ارسالی معتبر نیستند.")
        if existing is not None:
            # Removal is a soft delete: the tombstone must not block a later
            # re-add, otherwise a removed admin could never come back.
            existing.role = AdminRole.SUB
            existing.added_by = str(added_by)
            existing.is_active = True
            if normalized:
                existing.permissions = normalized
                existing.permission_overrides = permission_overrides_for(normalized)
            existing.save(
                update_fields=[
                    "role",
                    "permissions",
                    "permission_overrides",
                    "added_by",
                    "is_active",
                    "updated_at",
                ]
            )
            if not normalized:
                apply_default_permissions(existing)
            return existing
        new_admin = AdminUser.objects.create(
            user_id=key,
            platform=platform,
            role=AdminRole.SUB,
            permissions=normalized or sorted(ADMIN_ONLY),
            permission_overrides=permission_overrides_for(normalized) if normalized else None,
            added_by=str(added_by),
        )
        return new_admin

    @staticmethod
    def remove_admin(*, user_id: str, platform: str | None = None) -> bool:
        """Deactivate a sub-admin (the main admin can never be removed).

        Returns:
            ``True`` when a record was deactivated.
        """
        platform = platform or default_platform()
        if is_main_admin(user_id, platform):
            raise AdminError("مدیر اصلی حذف نمی‌شود.")
        updated = AdminUser.objects.filter(
            user_id=str(user_id), platform=platform, role=AdminRole.SUB
        ).update(is_active=False)
        return bool(updated)

    @staticmethod
    def set_permissions(
        *, user_id: str, permissions: Any, platform: str | None = None
    ) -> list[str]:
        """Replace a sub-admin's permission list.

        Returns:
            The new normalised permission list.
        """
        platform = platform or default_platform()
        record = AdminService.get(user_id, platform)
        if record is None:
            raise AdminError("مدیر پیدا نشد.")
        if record.is_main:
            raise AdminError("دسترسی مدیر اصلی قابل تغییر نیست.")
        record.permissions = normalize_permissions(permissions)
        record.permission_overrides = permission_overrides_for(record.permissions)
        record.save(update_fields=["permissions", "permission_overrides", "updated_at"])
        return record.permissions

    @staticmethod
    def is_critical(action: str) -> bool:
        """Return whether an action requires the main admin's approval."""
        return action in {c.value for c in CriticalAction}

    # --- approvals ---

    @staticmethod
    def request_approval(
        *,
        action: str,
        requested_by: str,
        description: str,
        payload: dict | None = None,
        platform: str | None = None,
    ) -> PendingApproval:
        """Queue a critical action for the main admin's approval.

        Args:
            action: One of :class:`CriticalAction`.
            requested_by: Sub-admin asking for the action.
            description: Persian summary shown to the main admin.
            payload: Data needed to execute the action later.
            platform: Platform name.

        Returns:
            The created :class:`PendingApproval`.
        """
        platform = platform or default_platform()
        return PendingApproval.objects.create(
            action=action,
            requested_by=str(requested_by),
            description=description[:255],
            payload=payload or {},
            platform=platform,
        )

    @staticmethod
    def pending_approvals(limit: int = 10) -> list[PendingApproval]:
        """Return pending approval requests (newest first)."""
        return list(
            PendingApproval.objects.filter(status=ApprovalStatus.PENDING).order_by("-created_at")[
                :limit
            ]
        )

    @staticmethod
    def approval_text(approval: PendingApproval) -> str:
        """Build the Persian approval message for the main admin.

        Args:
            approval: The pending request.

        Returns:
            A ready-to-send message.
        """
        return (
            "🔐 درخواست تایید از مدیر فرعی\n\n"
            f"عملیات: {approval.get_action_display()}\n"
            f"توضیح: {approval.description or '—'}\n"
            f"درخواست‌دهنده: {approval.requested_by}\n\n"
            "برای تایید یا رد از دکمه‌های زیر استفاده کنید."
        )

    @staticmethod
    def decide(
        *,
        approval_id: int,
        approved: bool,
        decided_by: str,
        executor: Callable[[PendingApproval], str] | None = None,
        platform: str | None = None,
    ) -> str:
        """Approve or reject a request and run the action on approval.

        Args:
            approval_id: Id of the :class:`PendingApproval`.
            approved: ``True`` to approve, ``False`` to reject.
            decided_by: Id of the deciding admin (must be the main admin).
            executor: Callable that performs the queued action.
            platform: Platform the decision is taken on (defaults to the
                active one) — each platform has its own owner id.

        Returns:
            A Persian result message to send back to the main admin.
        """
        if not is_main_admin(decided_by, platform):
            return "⛔️ فقط مدیر اصلی می‌تواند درخواست‌ها را تایید یا رد کند."

        with transaction.atomic():
            approval = PendingApproval.objects.select_for_update().filter(pk=approval_id).first()
            if approval is None:
                return "❌ درخواست پیدا نشد."
            if platform and approval.platform != str(platform):
                return "❌ این درخواست متعلق به این پلتفرم نیست."
            if approval.status != ApprovalStatus.PENDING:
                return f"ℹ️ این درخواست قبلاً {approval.get_status_display()} شده است."

            if not approved:
                approval.reject(decided_by=decided_by, reason="رد شد توسط مدیر اصلی")
                return "❌ درخواست رد شد."

            result = ""
            if executor is not None:
                try:
                    result = executor(approval) or "انجام شد."
                except Exception:
                    logger.exception("Approval %s failed", approval_id)
                    transaction.set_rollback(True)
                    return "⚠️ اجرای درخواست ناموفق بود؛ درخواست همچنان در انتظار تایید است."
            else:
                result = "تایید شد (بدون عملیات خودکار)."
            approval.approve(decided_by=decided_by, result=result)
        return f"✅ تایید شد.\n{result}"

    # --- statistics ---

    @staticmethod
    def stats(platform: str | None = None) -> dict[str, int]:
        """Return the numbers shown in the admin "آمار" section.

        Args:
            platform: Platform to count admins and approvals for; defaults to
                the active platform (an admin row belongs to one platform).

        Returns:
            Mapping of Persian-friendly counters.
        """
        from apps.payments.services import BalePaymentService
        from apps.subscriptions.services import SubscriptionService
        from apps.wallet.services import WalletService

        name = platform or default_platform()
        payments = BalePaymentService.stats()
        subs = SubscriptionService.stats()
        wallets = WalletService.stats()
        return {
            "wallets": wallets["wallets"],
            "total_balance": wallets["total_balance"],
            "transactions": wallets["transactions"],
            "payments": payments["payments"],
            "revenue": payments["revenue"],
            "subscriptions": subs["total"],
            "active_subscriptions": subs["active"],
            "admins": AdminUser.objects.filter(platform=name, is_active=True).count(),
            "pending_approvals": PendingApproval.objects.filter(
                status=ApprovalStatus.PENDING, platform=name
            ).count(),
        }

    @staticmethod
    def overview(platform: str | None = None) -> str:
        """Build the Persian "آمار" report.

        Args:
            platform: Platform to count admins and approvals for.

        Returns:
            A ready-to-send multi-line report.
        """
        data = AdminService.stats(platform)
        return (
            "📊 آمار کلی ربات\n\n"
            f"👛 کیف پول‌ها: {data['wallets']} کیف پول / "
            f"{data['total_balance']:,} ریال موجودی\n"
            f"💳 تراکنش‌های کیف پول: {data['transactions']}\n"
            f"🧾 صورتحساب‌ها: {data['payments']} (درآمد: {data['revenue']:,} ریال)\n"
            f"⭐ اشتراک‌ها: {data['subscriptions']} "
            f"({data['active_subscriptions']} فعال)\n"
            f"🛡 مدیران فعال: {data['admins']}\n"
            f"🔐 درخواست‌های در انتظار: {data['pending_approvals']}"
        )
