"""Reply keyboards for the in-bot admin panel."""

from __future__ import annotations

from collections.abc import Iterable

from apps.core.permissions import ALL_PERMISSIONS

from .permissions import OWNER_ONLY_LEGACY, expand_legacy

#: Persian label per permission, in menu order.
MENU_LABELS: dict[str, str] = {
    "stats": "📊 آمار",
    "users": "👥 کاربران",
    "wallet": "👛 کیف پول",
    "payments": "💳 پرداخت‌ها",
    "subscription": "⭐ اشتراک",
    "discount": "🎁 تخفیف",
    "plans": "📦 پلن",
    "admins": "🛡 ادمین",
    "broadcast": "📣 پیام",
    "settings": "⚙️ تنظیمات",
    "tickets": "📩 تیکت‌ها",
}

#: Order the buttons appear in the main admin menu.
MENU_ORDER: tuple[str, ...] = (
    "stats",
    "users",
    "wallet",
    "payments",
    "subscription",
    "discount",
    "plans",
    "admins",
    "broadcast",
    "settings",
    "tickets",
)


def legacy_menu_permissions(permissions: Iterable[str] | None) -> list[str] | None:
    """Map effective granular permissions to the legacy menu sections.

    Args:
        permissions: Effective granular permission keys; ``None`` means owner.

    Returns:
        Legacy menu keys available to the caller, or ``None`` for the owner.
    """
    if permissions is None:
        return None
    granted = {str(permission).strip() for permission in permissions}
    return [
        key
        for key in MENU_ORDER
        if key not in OWNER_ONLY_LEGACY
        and (key in granted or bool(granted.intersection(expand_legacy(key))))
    ]


def admin_keyboard(permissions: list[str] | None = None) -> list[list[str]]:
    """Build the admin reply keyboard for a set of permissions.

    Args:
        permissions: Keys the caller may use. ``None`` means full access.

    Returns:
        Rows of Persian button labels (empty list when no permission is granted).
    """
    allowed_permissions = legacy_menu_permissions(permissions)
    allowed = (
        MENU_ORDER
        if allowed_permissions is None
        else [key for key in MENU_ORDER if key in allowed_permissions]
    )
    return [[MENU_LABELS[key] for key in allowed[i : i + 2]] for i in range(0, len(allowed), 2)]


def permission_keys_from_labels(labels: list[str]) -> list[str]:
    """Map Persian button labels back to permission keys.

    Args:
        labels: Button labels pressed by the admin.

    Returns:
        The permission keys (unknown labels are ignored).
    """
    reverse = {label: key for key, label in MENU_LABELS.items()}
    return [reverse[label] for label in labels if label in reverse]


def admin_menu_text(permissions: list[str] | None = None) -> str:
    """Build the Persian text shown above the admin keyboard."""
    allowed = legacy_menu_permissions(permissions)
    if allowed is None:
        return "🛡 پنل مدیریت\n\nیکی از بخش‌های زیر را انتخاب کنید:"
    if not allowed:
        return "⛔️ هیچ دسترسی فعالی برای شما ثبت نشده است."
    rows = ["🛡 پنل مدیریت", ""]
    for key in allowed:
        if key in MENU_LABELS:
            rows.append(f"• {MENU_LABELS[key]}")
    rows += ["", "یکی از گزینه‌های زیر را انتخاب کنید:"]
    return "\n".join(rows)


def approval_buttons(approval_id: int) -> list[tuple[str, str]]:
    """Build the inline buttons shown to the main admin.

    Args:
        approval_id: The :class:`~apps.adminpanel.models.PendingApproval` id.

    Returns:
        ``[(label, callback_data), ...]`` pairs.
    """
    return [
        ("✅ تایید", f"appr:ok:{approval_id}"),
        ("❌ رد", f"appr:no:{approval_id}"),
    ]


__all__ = [
    "ALL_PERMISSIONS",
    "MENU_LABELS",
    "admin_keyboard",
    "admin_menu_text",
    "approval_buttons",
    "legacy_menu_permissions",
    "permission_keys_from_labels",
]
