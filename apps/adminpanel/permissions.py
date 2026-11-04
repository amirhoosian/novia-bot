"""Canonical permission catalog and ordinary-admin permission resolution."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from apps.adminpanel.auth import Identity
    from apps.adminpanel.models import AdminUser


class Permission:
    """Stable names for admin actions."""

    ADMINS_MANAGE = "admins.manage"
    SETTINGS_MANAGE = "settings.manage"
    OWNER_MANAGE = "owner.manage"
    BOT_STATUS = "bot.status"
    CHANNEL_MANAGE = "channel.manage"
    ACTIVITY_VIEW = "activity.view"
    TOOLS_HISTORY = "tools.history"
    PRODUCTS_MANAGE = "products.manage"
    SALES_MANAGE = "sales.manage"
    BROADCAST_SEND = "broadcast.send"
    USERS_VIEW = "users.view"
    USERS_MANAGE = "users.manage"
    USERS_MESSAGE = "users.message"
    WALLET_VIEW = "wallet.view"
    WALLET_ADJUST = "wallet.adjust"
    PAYMENTS_VIEW = "payments.view"
    PAYMENTS_MANAGE = "payments.manage"
    PRODUCTS_VIEW = "products.view"
    STATISTICS_VIEW = "statistics.view"


PERMISSION_CATALOG: dict[str, tuple[str, str]] = {
    Permission.USERS_VIEW: ("👥 مشاهده کاربران", "مشاهده پروفایل و جستجوی کاربران"),
    Permission.USERS_MANAGE: ("🛡 مدیریت کاربران", "مسدودسازی، ویژه‌سازی و تغییر وضعیت کاربران"),
    Permission.USERS_MESSAGE: ("✉️ پیام به کاربر", "ارسال پیام تکی به کاربر"),
    Permission.WALLET_VIEW: ("💰 مشاهده مالی", "مشاهده موجودی و تراکنش‌ها"),
    Permission.WALLET_ADJUST: ("💳 تغییر موجودی", "افزودن یا کسر موجودی"),
    Permission.PAYMENTS_VIEW: ("🧾 مشاهده پرداخت‌ها", "مشاهده پرداخت‌ها و شارژها"),
    Permission.PAYMENTS_MANAGE: ("✅ مدیریت پرداخت‌ها", "تایید یا رد پرداخت‌ها"),
    Permission.PRODUCTS_VIEW: ("📦 مشاهده محصولات", "مشاهده پلن‌ها و محصولات"),
}

OWNER_ONLY: frozenset[str] = frozenset(
    {
        Permission.ADMINS_MANAGE,
        Permission.SETTINGS_MANAGE,
        Permission.OWNER_MANAGE,
        Permission.BOT_STATUS,
        Permission.CHANNEL_MANAGE,
        Permission.ACTIVITY_VIEW,
        Permission.TOOLS_HISTORY,
        Permission.STATISTICS_VIEW,
        Permission.PRODUCTS_MANAGE,
        Permission.SALES_MANAGE,
        Permission.BROADCAST_SEND,
    }
)
ADMIN_ONLY: frozenset[str] = frozenset(PERMISSION_CATALOG)
OWNER_ONLY_LEGACY: frozenset[str] = frozenset(
    {"admins", "settings", "broadcast", "discount", "stats"}
)

LEGACY_PERMISSION_MAP: dict[str, tuple[str, ...]] = {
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
    "payments": ("payments.view", "payments.manage"),
}

ADMIN_PERMISSIONS = PERMISSION_CATALOG


def expand_legacy(legacy_keys: Iterable[object] | str | None) -> frozenset[str]:
    """Expand legacy names to ordinary-admin permissions.

    Args:
        legacy_keys: Legacy names or one name.

    Returns:
        Ordinary-admin permission keys.
    """
    if isinstance(legacy_keys, str):
        legacy_keys = (legacy_keys,)
    out: set[str] = set()
    for key in legacy_keys or ():
        out.update(
            perm for perm in LEGACY_PERMISSION_MAP.get(str(key).strip(), ()) if perm in ADMIN_ONLY
        )
    return frozenset(out)


def effective_admin_permissions(admin_user: AdminUser) -> frozenset[str]:
    """Resolve an admin's default and overridden permissions.

    Args:
        admin_user: Admin record.

    Returns:
        Effective ordinary-admin permissions.
    """
    if not admin_user.is_active:
        return frozenset()
    raw = admin_user.permissions or []
    granted = set(ADMIN_ONLY)
    granted.update(str(key).strip() for key in raw if str(key).strip() in ADMIN_ONLY)
    granted.update(expand_legacy(raw))
    overrides = getattr(admin_user, "permission_overrides", None)
    if overrides is not None:
        if not isinstance(overrides, dict):
            return frozenset()
        for key in ADMIN_ONLY:
            if key in overrides:
                if overrides[key] is True:
                    granted.add(key)
                else:
                    granted.discard(key)
    return frozenset(granted)


def permission_overrides_for(permissions: object) -> dict[str, bool]:
    """Build a complete override map from an owner selection.

    Args:
        permissions: Selected names.

    Returns:
        Boolean decision for every ordinary permission.
    """
    if isinstance(permissions, str):
        values: Iterable[object] = permissions.replace("،", ",").replace(";", ",").split(",")
    elif isinstance(permissions, (list, tuple, set, frozenset)):
        values = permissions
    else:
        values = () if permissions is None else (permissions,)
    selected = {str(value).strip() for value in values}
    enabled = {key for key in selected if key in ADMIN_ONLY}
    enabled.update(expand_legacy(selected))
    return {key: key in enabled for key in ADMIN_ONLY}


def has_admin_permission(admin_user: AdminUser, permission: str) -> bool:
    """Check one admin record against the canonical rules.

    Args:
        admin_user: An ``AdminUser`` record.
        permission: Legacy or granular key.

    Returns:
        Whether it is authorized.
    """
    from apps.core.permissions import is_main_admin

    if is_main_admin(admin_user.user_id, admin_user.platform):
        return True
    if permission in OWNER_ONLY or permission in OWNER_ONLY_LEGACY:
        return False
    granted = effective_admin_permissions(admin_user)
    if permission in granted:
        return True
    return bool(granted.intersection(expand_legacy((permission,))))


def has_permission(identity: Identity, permission: str) -> bool:
    """Check one resolved identity.

    Args:
        identity: The resolved caller.
        permission: Permission key.

    Returns:
        Whether it may proceed.
    """
    return bool(identity.is_staff and identity.can(permission))


def apply_default_permissions(admin_user: AdminUser) -> list[str]:
    """Persist the effective set without changing explicit overrides.

    Args:
        admin_user: An ``AdminUser`` instance.

    Returns:
        Stored effective permission keys.
    """
    resolved = sorted(effective_admin_permissions(admin_user))
    if list(admin_user.permissions or []) != resolved:
        admin_user.permissions = resolved
        admin_user.save(update_fields=["permissions", "updated_at"])
    return resolved
