"""Permission boundaries that no permission list can widen.

A sub-admin's ``permissions`` JSON decides *which sections* they may open
(stats, users, wallet …). Three kinds of action are categorically outside that
list — they belong to the owner alone:

* giving or taking away an admin role (nobody promotes their own boss);
* money policy — creating/editing plans, prices and tariffs;
* irreversible data deletion and the global bot switches.

Keeping the rules here (instead of inline in each command) means the bot
commands, the approval queue and the Mini App all enforce the *same* answer,
and the boundary is testable in one place.
"""

from __future__ import annotations

from apps.core.permissions import is_main_admin

#: Action id → Persian label, used in the denial message.
MAIN_ONLY_ACTIONS: dict[str, str] = {
    "manage_admins": "افزودن/حذف یا تغییر دسترسی مدیر",
    "grant_role": "دادن نقش مدیریتی",
    "pricing": "تغییر پلن، قیمت یا تعرفه",
    "delete_user": "حذف اطلاعات کاربر",
    "global_settings": "تنظیمات سراسری ربات",
}

#: Roles only the owner may hand out (a sub-admin may never reach them).
RESTRICTED_ROLES = frozenset({"admin", "owner"})

#: The message every boundary denial sends (one wording everywhere).
DENIED = "⛔️ این عملیات فقط برای مدیر اصلی (مالک) ربات است."


class RbacError(Exception):
    """Raised when an actor crosses a hard boundary."""


def is_superadmin(user_id: str, platform: str | None = None) -> bool:
    """Return whether ``user_id`` is the owner (the configured main admin)."""
    return is_main_admin(str(user_id), platform)


def can(user_id: str, action: str, platform: str | None = None) -> bool:
    """Return whether a user may perform a hard-boundary action.

    Args:
        user_id: Caller id.
        action: One of :data:`MAIN_ONLY_ACTIONS`.
        platform: Platform name; defaults to the active platform.

    Returns:
        ``True`` only for the owner. Unknown action ids are refused too, so a
        typo fails closed.
    """
    if action not in MAIN_ONLY_ACTIONS:  # pragma: no cover - defensive
        return False
    return is_superadmin(user_id, platform)


def assert_can(user_id: str, action: str, platform: str | None = None) -> None:
    """Raise :class:`RbacError` unless the owner may perform ``action``.

    Args:
        user_id: Caller id.
        action: One of :data:`MAIN_ONLY_ACTIONS`.
        platform: Platform name.

    Raises:
        RbacError: With the shared Persian denial message.
    """
    if not can(user_id, action, platform):
        raise RbacError(DENIED)


def may_grant_role(actor_id: str, role: str, platform: str | None = None) -> bool:
    """Return whether ``actor_id`` may hand ``role`` to somebody.

    Only the owner may grant an admin/owner role — that is the rule that stops
    a sub-admin from promoting themselves or anybody else.

    Args:
        actor_id: Who is asking.
        role: Target role (``free``, ``premium``, ``admin``, ``owner``).
        platform: Platform name.

    Returns:
        ``True`` when the grant is allowed.
    """
    if role in RESTRICTED_ROLES:
        return is_superadmin(actor_id, platform)
    # Non-privileged roles may only be changed by staff, never by users.
    from apps.core.roles import RoleService

    return RoleService.is_staff(user_id=str(actor_id), platform=platform)


def deny_message(action: str = "") -> str:
    """Return the denial text for ``action`` (shared wording)."""
    label = MAIN_ONLY_ACTIONS.get(action, "")
    if not label:
        return DENIED
    return f"{DENIED}\n({label} فقط برای مدیر اصلی)"


__all__ = [
    "DENIED",
    "MAIN_ONLY_ACTIONS",
    "RESTRICTED_ROLES",
    "RbacError",
    "assert_can",
    "can",
    "deny_message",
    "is_superadmin",
    "may_grant_role",
]
