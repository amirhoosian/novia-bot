"""Unified authorization: the single source of truth for roles and permissions.

Both the Telegram bot and the WebApp resolve identity, role and permissions
through :class:`AdminAuth`. Nothing else decides whether a user may perform a
privileged operation — the bot callbacks and the WebApp endpoints are thin
adapters that delegate here.

Role ladder (strongest first)::

    owner → admin → special → free

``owner`` is the configured main admin (``<PLATFORM>_ADMIN_USER_ID``).
``admin`` is an active ``AdminUser`` row. ``special`` is an admin-managed
designation (independent of paid subscription).
``free`` is everybody else.

Admin management (create/remove/promote/grant permissions) is reserved for
the owner and is enforced here, not in the UI.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from apps.core.permissions import is_main_admin

logger = logging.getLogger(__name__)

#: Granular Admin permissions. ``None`` inside a tuple means "owner only".
ADMIN_PERMISSIONS: dict[str, tuple[str, str]] = {
    "users.view": ("👥 مشاهده کاربران", "مشاهده پروفایل و جستجوی کاربران"),
    "users.manage": ("🛡 مدیریت کاربران", "مسدودسازی، ویژه‌سازی و تغییر وضعیت کاربران"),
    "users.message": ("✉️ پیام به کاربر", "ارسال پیام تکی به کاربر"),
    "wallet.view": ("💰 مشاهده مالی", "مشاهده موجودی و تراکنش‌ها"),
    "wallet.adjust": ("💳 تغییر موجودی", "افزودن یا کسر موجودی"),
    "payments.view": ("🧾 مشاهده پرداخت‌ها", "مشاهده پرداخت‌ها و شارژها"),
    "payments.manage": ("✅ مدیریت پرداخت‌ها", "تایید یا رد پرداخت‌ها"),
    "products.view": ("📦 مشاهده محصولات", "مشاهده پلن‌ها و محصولات"),
    "products.manage": ("✏️ مدیریت محصولات", "ساخت، ویرایش و حذف پلن‌ها"),
    "sales.manage": ("🛒 کنترل فروش", "باز/بسته کردن فروش"),
    "broadcast.send": ("📢 پیام همگانی", "ارسال پیام به همه کاربران"),
    "statistics.view": ("📊 مشاهده آمار", "مشاهده آمار و گزارش‌ها"),
    "activity.view": ("📜 گزارش فعالیت", "مشاهده لاگ فعالیت مدیران"),
}

#: Permissions that only the owner may ever hold — an Admin can never be
#: granted these, no matter what the request says.
OWNER_ONLY_ACTIONS = frozenset(
    {
        "admins.manage",
        "settings.manage",
        "owner.manage",
    }
)

#: Legacy flat permission keys (kept for backward compatibility with the
#: existing ``AdminUser.permissions`` JSON list and ``rbac.py``).
_LEGACY_MAP: dict[str, tuple[str, ...]] = {
    "stats": ("statistics.view",),
    "users": ("users.view", "users.manage", "users.message"),
    "wallet": ("wallet.view", "wallet.adjust"),
    "subscription": ("users.manage",),
    "discount": ("products.manage",),
    "plans": ("products.view", "products.manage"),
    "admins": ("admins.manage",),
    "broadcast": ("broadcast.send",),
    "settings": ("settings.manage",),
    "tickets": ("users.view",),
}


@dataclass(frozen=True)
class Identity:
    """The resolved identity of one caller.

    Attributes:
        user_id: Platform user id.
        platform: Platform name.
        role: One of ``owner`` / ``admin`` / ``special`` / ``free``.
        is_special: Whether the user has an active special user designation (admin-managed).
        is_special_ai_enabled: Whether the user has AI access via special designation.
        special_ai_allowance: Remaining AI allowance (credits/requests) for special user.
        special_ai_expires_at: Expiration of AI access for special user.
        special_file_expires_at: Expiration of elevated file access for special user.
        special_expires_at: Expiration of special user designation.
        permissions: Frozenset of granted permission keys (owner → all).
        is_owner: Whether this is the configured main admin.
        is_admin: Whether this is an active ``AdminUser`` row.
    """

    user_id: str
    platform: str
    role: str
    is_special: bool
    is_special_ai_enabled: bool
    special_ai_allowance: int
    special_ai_expires_at: datetime | None
    special_file_expires_at: datetime | None
    special_expires_at: datetime | None
    permissions: frozenset[str]
    is_owner: bool
    is_admin: bool

    def can(self, permission: str) -> bool:
        """Whether this identity holds ``permission``.

        Args:
            permission: Permission key, e.g. ``users.manage``.

        Returns:
            ``True`` for the owner (always), or when the key is granted and
            not reserved for the owner.
        """
        if self.is_owner:
            return True
        if permission in OWNER_ONLY_ACTIONS:
            return False
        return permission in self.permissions

    def can_any(self, *permissions: str) -> bool:
        """Whether this identity holds at least one of ``permissions``."""
        return any(self.can(p) for p in permissions)

    @property
    def is_staff(self) -> bool:
        """Whether the caller is Owner or Admin."""
        return self.is_owner or self.is_admin


class AuthorizationError(Exception):
    """Raised when an identity attempts an action it is not allowed to take."""


def expand_legacy(legacy_keys) -> frozenset[str]:
    """Expand legacy flat permission keys into granular permission keys.

    Args:
        legacy_keys: Iterable of legacy keys (``stats``, ``users`` …).

    Returns:
        The union of the granular keys each legacy key maps to. Owner-only
        keys (``admins``, ``settings``) are never granted here — they stay
        reserved for the owner.
    """
    out: set[str] = set()
    for key in legacy_keys or []:
        for granular in _LEGACY_MAP.get(str(key).strip(), ()):
            if granular in OWNER_ONLY_ACTIONS:
                continue
            out.add(granular)
    return frozenset(out)


class AdminAuth:
    """Resolve identity, role and permissions for both interfaces."""

    # --- resolution ---

    @staticmethod
    def resolve(*, user_id: str, platform: str) -> Identity:
        """Resolve the effective identity of a caller.

        Both the Telegram bot and the WebApp call this, so a role change in
        either interface is visible immediately in the other — the database
        is the only source of truth.

        Args:
            user_id: Platform user id.
            platform: Platform name.

        Returns:
            The resolved :class:`Identity`.
        """
        from django.utils import timezone

        from apps.users.models import UserProfile

        uid = str(user_id)
        owner = is_main_admin(uid, platform)

        perms: set[str] = set()
        is_admin = False
        if not owner:
            row = _admin_row(uid, platform)
            if row is not None:
                is_admin = True
                perms |= expand_legacy(row.permissions)
                perms |= {str(p).strip() for p in row.permissions or [] if "." in str(p)}

        # Check for special user designation
        is_special = False
        is_special_ai_enabled = False
        special_ai_allowance = 0
        special_ai_expires_at = None
        special_file_expires_at = None
        special_expires_at = None

        if not owner and not is_admin:
            # Check for special user designation (admin-managed)
            profile = UserProfile.objects.filter(platform=platform, user_id=uid).first()

            if profile is not None:
                now = timezone.now()
                is_special = profile.is_special
                special_expires_at = profile.special_expires_at

                if is_special and special_expires_at is not None:
                    if special_expires_at <= now:
                        is_special = False
                        special_expires_at = None

                if is_special:
                    is_special_ai_enabled = profile.is_special_ai_enabled
                    special_ai_allowance = profile.special_ai_allowance
                    special_ai_expires_at = profile.special_ai_expires_at
                    special_file_expires_at = profile.special_file_expires_at

                    # Check if AI access has expired
                    if special_ai_expires_at is not None and special_ai_expires_at <= now:
                        is_special_ai_enabled = False
                        special_ai_allowance = 0
                        special_ai_expires_at = None

                    # Check if file access has expired
                    if special_file_expires_at is not None and special_file_expires_at <= now:
                        special_file_expires_at = None

        # A valid paid subscription is tracked separately: it must never set
        # ``is_special`` (admin-managed designation), only the role.
        has_subscription = False
        if not owner and not is_admin and not is_special:
            has_subscription = _has_valid_subscription(uid, platform)

        if owner:
            role = "owner"
        elif is_admin:
            role = "admin"
        elif is_special or has_subscription:
            role = "premium"
        else:
            role = "free"

        return Identity(
            user_id=uid,
            platform=platform,
            role=role,
            is_special=is_special,
            is_special_ai_enabled=is_special_ai_enabled,
            special_ai_allowance=special_ai_allowance,
            special_ai_expires_at=special_ai_expires_at,
            special_file_expires_at=special_file_expires_at,
            special_expires_at=special_expires_at,
            permissions=frozenset(perms),
            is_owner=owner,
            is_admin=is_admin,
        )

    # --- authorization ---

    @staticmethod
    def authorize(identity: Identity, permission: str) -> None:
        """Raise :class:`AuthorizationError` unless the identity may act.

        Args:
            identity: The resolved identity of the caller.
            permission: Required permission key.

        Raises:
            AuthorizationError: When the permission is missing.
        """
        if not identity.can(permission):
            raise AuthorizationError(_denial_message(permission))

    @staticmethod
    def is_authorized(identity: Identity, permission: str) -> bool:
        """Whether ``identity`` holds ``permission`` (never raises)."""
        return identity.can(permission)

    # --- owner-only admin management ---

    @staticmethod
    def grant_admin(*, actor: Identity, user_id: str, permissions) -> None:
        """Create or re-activate an Admin row.

        The row itself is written by
        :meth:`apps.adminpanel.services.AdminService.add_sub_admin` — the one
        implementation the bot commands, the approval executors and this API
        all share — so every surface accepts the same permission keys and
        re-activates a removed admin the same way.

        Args:
            actor: The acting identity — must be the owner.
            user_id: The user to promote.
            permissions: Legacy or granular permission keys.

        Raises:
            AuthorizationError: When the actor is not the owner, the target
                is the owner, or the target already is an active admin.
        """
        _require_owner(actor, "admins.manage")
        target = str(user_id)
        if is_main_admin(target, actor.platform):
            raise AuthorizationError("مدیر اصلی قابل تغییر نیست.")
        _validate_permissions(permissions)
        from .services import AdminError, AdminService

        try:
            AdminService.add_sub_admin(
                user_id=target,
                added_by=actor.user_id,
                permissions=permissions,
                platform=actor.platform,
            )
        except AdminError as exc:
            raise AuthorizationError(str(exc)) from exc

    @staticmethod
    def revoke_admin(*, actor: Identity, user_id: str) -> None:
        """Deactivate an Admin row.

        Args:
            actor: The acting identity — must be the owner.
            user_id: The Admin to demote.

        Raises:
            AuthorizationError: When the actor is not the owner, or the
                target is the owner.
        """
        _require_owner(actor, "admins.manage")
        target = str(user_id)
        if is_main_admin(target, actor.platform):
            raise AuthorizationError("مدیر اصلی قابل حذف نیست.")
        from .services import AdminError, AdminService

        try:
            AdminService.remove_admin(user_id=target, platform=actor.platform)
        except AdminError as exc:
            raise AuthorizationError(str(exc)) from exc

    @staticmethod
    def set_permissions(*, actor: Identity, user_id: str, permissions) -> None:
        """Replace an Admin's permission list.

        Args:
            actor: The acting identity — must be the owner.
            user_id: The Admin to change.
            permissions: New permission keys.

        Raises:
            AuthorizationError: When the actor is not the owner, the target
                is the owner, the payload contains an owner-only key, or no
                active Admin record exists for the target.
        """
        _require_owner(actor, "admins.manage")
        target = str(user_id)
        if is_main_admin(target, actor.platform):
            raise AuthorizationError("دسترسی مدیر اصلی قابل تغییر نیست.")
        _validate_permissions(permissions)
        from .services import AdminError, AdminService

        try:
            AdminService.set_permissions(
                user_id=target, permissions=permissions, platform=actor.platform
            )
        except AdminError as exc:
            raise AuthorizationError(str(exc)) from exc


# --- helpers ---------------------------------------------------------------


def _admin_row(user_id: str, platform: str):
    """Return the active ``AdminUser`` row, or ``None``."""
    from apps.adminpanel.models import AdminUser

    return (
        AdminUser.objects.filter(user_id=str(user_id), platform=str(platform), is_active=True)
        .order_by("-role", "-updated_at")
        .first()
    )


def _has_valid_subscription(user_id: str, platform: str) -> bool:
    """Whether the user holds a valid paid subscription."""
    from apps.subscriptions.services import SubscriptionService

    return SubscriptionService.current(user_id=user_id, platform=platform) is not None


def _require_owner(actor: Identity, action: str) -> None:
    """Raise unless ``actor`` is the owner."""
    if not actor.is_owner:
        raise AuthorizationError(_denial_message(action))


def _validate_permissions(permissions) -> None:
    """Raise when the payload contains an owner-only key."""
    for key in _normalize(permissions):
        if key in OWNER_ONLY_ACTIONS:
            raise AuthorizationError(f"دسترسی «{key}» فقط برای مالک است.")
        if "." in key and key not in ADMIN_PERMISSIONS:
            raise AuthorizationError(f"دسترسی ناشناخته: {key}")


def _normalize(permissions) -> set[str]:
    """Normalize a permission payload into a set of valid keys."""
    if permissions is None:
        return set()
    if isinstance(permissions, str):
        items = permissions.replace("،", ",").replace(";", ",").split(",")
    elif isinstance(permissions, (list, tuple, set)):
        items = list(permissions)
    else:
        items = [permissions]
    out: set[str] = set()
    for item in items:
        key = str(item).strip().lower()
        if not key:
            continue
        if key in _LEGACY_MAP:
            out |= {k for k in expand_legacy([key]) if k not in OWNER_ONLY_ACTIONS}
            out.add(key)  # keep the legacy key for the stored JSON
        else:
            out.add(key)
    return out


def _denial_message(permission: str) -> str:
    """The Persian denial message for a permission."""
    if permission in OWNER_ONLY_ACTIONS:
        return "⛔️ این عملیات فقط برای مدیر اصلی (مالک) ربات است."
    label = ADMIN_PERMISSIONS.get(permission, (permission, ""))[0]
    return f"⛔️ شما دسترسی «{label}» را ندارید."


__all__ = [
    "ADMIN_PERMISSIONS",
    "OWNER_ONLY_ACTIONS",
    "AdminAuth",
    "AuthorizationError",
    "Identity",
    "expand_legacy",
]
