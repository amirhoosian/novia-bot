"""Reply keyboards for the in-bot admin panel."""

from __future__ import annotations

from apps.core.permissions import ALL_PERMISSIONS

#: Persian label per permission, in menu order.
MENU_LABELS: dict[str, str] = {
    "stats": "📊 آمار",
    "users": "👥 کاربران",
    "wallet": "👛 کیف پول",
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
    "subscription",
    "discount",
    "plans",
    "admins",
    "broadcast",
    "settings",
    "tickets",
)


def admin_keyboard(permissions: list[str] | None = None) -> list[list[str]]:
    """Build the admin reply keyboard for a set of permissions.

    Args:
        permissions: Keys the caller may use. ``None`` means full access.

    Returns:
        Rows of Persian button labels (empty list when no permission is granted).
    """
    allowed = MENU_ORDER if permissions is None else [k for k in MENU_ORDER if k in permissions]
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
    if permissions is None:
        return "🛡 پنل مدیریت\n\nیکی از بخش‌های زیر را انتخاب کنید:"
    if not permissions:
        return "⛔️ هیچ دسترسی فعالی برای شما ثبت نشده است."
    rows = ["🛡 پنل مدیریت", ""]
    for key in permissions:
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
    "permission_keys_from_labels",
]
