"""Role resolution and per-role file limits for the WebApp.

The bot already knows two independent things about a person: whether they are
an administrator (:mod:`apps.adminpanel`) and whether they hold a paid plan
(:mod:`apps.subscriptions`). The WebApp needs a single answer — *what may this
user do right now* — so this module folds both into one ordered role:

``free`` → ``premium`` → ``admin`` → ``owner``

The role decides exactly one user-visible thing today: how large a file they
may convert. Everything else (which pages render, which buttons appear) is
derived from the same call, so the front end can never be more permissive than
the API.

Nothing here reads ``UserProfile.role`` directly — always go through
:class:`RoleService`, because the *effective* role is the maximum of the stored
role, the admin panel's answer and the main-admin id.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from apps.core.system_config import LIMITS_DEFAULTS
from apps.users.models import ROLE_ORDER, UserProfile, UserRole

logger = logging.getLogger(__name__)

#: Largest basic file a regular user may convert (10 MiB). This is a resource
#: safety ceiling, not a premium entitlement; the owner may tune it through
#: the existing service-limits configuration endpoint.
FREE_FILE_LIMIT_BYTES = LIMITS_DEFAULTS["max_file_bytes_free"]

#: The guard every conversion runs behind, regardless of role. It exists to
#: keep a 20 MB+ upload from eating a worker's memory, not to sell a plan.
HARD_FILE_LIMIT_BYTES = 20 * 1024 * 1024

#: Role → emoji + Persian label shown as the badge in the header.
ROLE_BADGES: dict[str, str] = {
    str(UserRole.OWNER): "👑 مدیر اصلی",
    str(UserRole.ADMIN): "🛡️ ادمین",
    str(UserRole.PREMIUM): "⚡ کاربر ویژه",
    str(UserRole.FREE): "👤 کاربر عادی",
}

#: Rank of each role, used to take the maximum of several signals.
_ROLE_RANK: dict[str, int] = {role: index for index, role in enumerate(ROLE_ORDER)}


class RoleError(Exception):
    """Raised when a caller asks for a role change that is not allowed."""


@dataclass(frozen=True)
class RoleFacts:
    """Everything the WebApp needs to know about one user's access level."""

    role: str
    badge: str
    max_file_bytes: int
    unlimited: bool
    is_staff: bool

    def as_dict(self) -> dict:
        """Return the JSON shape the Mini App consumes."""
        return {
            "role": self.role,
            "badge": self.badge,
            "max_file_bytes": self.max_file_bytes,
            "unlimited": self.unlimited,
            "is_staff": self.is_staff,
        }


def human_size(size: int) -> str:
    """Format a byte count the way the Persian UI shows it.

    Args:
        size: Byte count.

    Returns:
        e.g. ``"۱۰ مگابایت"`` or ``"۱۲ کیلوبایت"`` — Persian digits, because this
        string goes straight into the Mini App's warning banner.
    """
    if size >= 1024 * 1024:
        value, unit = size / (1024 * 1024), "مگابایت"
    elif size >= 1024:
        value, unit = size / 1024, "کیلوبایت"
    else:
        value, unit = size, "بایت"
    rendered = str(int(value)) if float(value).is_integer() else f"{value:.1f}"
    return f"{_to_persian_digits(rendered)} {unit}"


def _to_persian_digits(value: str) -> str:
    """Translate ASCII digits into their Persian equivalents."""
    return value.translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def max_file_bytes(role: str) -> int:
    """Return the conversion size limit for a role.

    The ceiling comes from the live ``service_limits`` section (SuperAdmin
    panel) and falls back to today's constants, so a fresh install behaves
    exactly like the un-configured bot.

    Args:
        role: One of :class:`~apps.users.models.UserRole`.

    Returns:
        ``max_file_bytes_free`` for ``free``, ``max_file_bytes_pro`` otherwise.
    """
    from apps.core import system_config

    limits = system_config.service_limits()
    key = "max_file_bytes_free" if role == str(UserRole.FREE) else "max_file_bytes_pro"
    try:
        value = int(limits.get(key, 0))
    except (TypeError, ValueError):
        value = 0
    if value > 0:
        return value
    return FREE_FILE_LIMIT_BYTES if role == str(UserRole.FREE) else HARD_FILE_LIMIT_BYTES


def badge_for(role: str) -> str:
    """Return the emoji + Persian label for a role badge."""
    return ROLE_BADGES.get(role, ROLE_BADGES[str(UserRole.FREE)])


class RoleService:
    """Resolve, check and change a user's role.

    Every method is a staticmethod so the WebApp, the bot commands and the
    admin panel all ask the same question the same way.
    """

    @staticmethod
    def _strongest(*candidates: str) -> str:
        """Return the highest-ranked role among ``candidates``.

        :data:`ROLE_ORDER` lists the most privileged role first, so a *lower*
        rank means a *stronger* role.
        """
        best = str(UserRole.FREE)
        for candidate in candidates:
            if candidate and _ROLE_RANK.get(candidate, 99) < _ROLE_RANK[best]:
                best = candidate
        return best

    @staticmethod
    def stored(*, user_id: str, platform: str) -> str:
        """Return the role written on the profile row (no escalation).

        Args:
            user_id: Platform user id.
            platform: Platform name.

        Returns:
            The stored role, ``free`` when there is no profile at all.
        """
        profile = UserProfile.objects.filter(platform=platform, user_id=str(user_id)).first()
        return profile.role if profile and profile.role in _ROLE_RANK else str(UserRole.FREE)

    @staticmethod
    def resolve(*, user_id: str, platform: str) -> str:
        """Return the *effective* role of a user.

        The stored role is raised to ``admin``/``owner`` when the admin panel
        already grants it, so a user promoted in the bot keeps the access in
        the WebApp without a second, manual sync.

        Args:
            user_id: Platform user id.
            platform: Platform name.

        Returns:
            The strongest of: stored role, admin-panel role, subscription.
        """
        from apps.adminpanel.models import AdminRole, AdminUser
        from apps.subscriptions.services import SubscriptionService

        role = RoleService.stored(user_id=user_id, platform=platform)

        admin_row = AdminUser.objects.filter(
            platform=platform, user_id=str(user_id), is_active=True
        ).first()
        if admin_row is not None:
            role = RoleService._strongest(
                role,
                str(UserRole.OWNER) if admin_row.role == AdminRole.MAIN else str(UserRole.ADMIN),
            )

        from apps.core.permissions import is_main_admin

        if is_main_admin(str(user_id), platform):
            role = str(UserRole.OWNER)

        subscription = SubscriptionService.get(user_id=user_id, platform=platform)
        if subscription is not None and subscription.is_valid and role == str(UserRole.FREE):
            role = str(UserRole.PREMIUM)

        return role

    @staticmethod
    def facts(*, user_id: str, platform: str) -> RoleFacts:
        """Return the full access picture for the header and the API guard.

        The effective file ceiling is the active plan's ``file_max_mb``
        quota when the operator set one; otherwise it is the role/global
        limit from :func:`max_file_bytes`.
        """
        role = RoleService.resolve(user_id=user_id, platform=platform)
        limit = max_file_bytes(role)
        try:
            from apps.billing.services import QuotaService

            plan_limit = QuotaService.file_max_bytes(user_id=user_id, platform=platform)
        except Exception as exc:  # pragma: no cover - quota store is fail-open
            logger.warning("Plan file quota unavailable: %s", exc)
            plan_limit = None
        if plan_limit:
            limit = plan_limit
        return RoleFacts(
            role=role,
            badge=badge_for(role),
            max_file_bytes=limit,
            unlimited=limit >= HARD_FILE_LIMIT_BYTES,
            is_staff=role in (str(UserRole.ADMIN), str(UserRole.OWNER)),
        )

    @staticmethod
    def check_size(*, user_id: str, platform: str, size: int) -> RoleFacts:
        """Enforce the per-role file limit before any processing starts.

        This is the server-side half of the UI's ``آماده تبدیل رایگان`` badge:
        the browser may *offer* the file, but only this check decides.

        Args:
            user_id: Platform user id.
            platform: Platform name.
            size: Size of the uploaded file in bytes.

        Returns:
            The role facts when the file is allowed.

        Raises:
            RoleError: When the file is empty, or larger than the role allows.
        """
        facts = RoleService.facts(user_id=user_id, platform=platform)
        if size <= 0:
            raise RoleError("فایل خالی است.")
        if size > facts.max_file_bytes:
            raise RoleError(
                f"❌ حجم فایل بیش از حد مجاز است "
                f"({human_size(size)} > {human_size(facts.max_file_bytes)}).\n"
                f"حداکثر اندازه فایل / Maximum allowed file size: "
                f"{human_size(facts.max_file_bytes)}."
            )
        return facts

    @staticmethod
    def is_staff(*, user_id: str, platform: str) -> bool:
        """Whether the user may open the admin page (owner or admin)."""
        return RoleService.resolve(user_id=user_id, platform=platform) in (
            str(UserRole.ADMIN),
            str(UserRole.OWNER),
        )

    @staticmethod
    def set_role(*, user_id: str, platform: str, role: str) -> RoleFacts:
        """Change a user's role and return their new access facts.

        Args:
            user_id: Whose role to change.
            platform: Platform name.
            role: Target role; must be a valid :class:`UserRole` value.

        Returns:
            The user's role facts after the change.

        Raises:
            RoleError: For an unknown role, or when demoting the main admin.
        """
        if role not in _ROLE_RANK:
            raise RoleError("نقش نامعتبر است.")

        from apps.core.permissions import is_main_admin

        target = str(user_id)
        if is_main_admin(target, platform) and role != str(UserRole.OWNER):
            raise RoleError("نقش مدیر اصلی قابل تغییر نیست.")

        profile, _created = UserProfile.objects.get_or_create(
            platform=platform, user_id=target, defaults={"role": role}
        )
        if profile.role != role:
            profile.role = role
            profile.save(update_fields=["role"])
            logger.info("Role changed: %s:%s -> %s", platform, target, role)
        return RoleService.facts(user_id=target, platform=platform)


__all__ = [
    "FREE_FILE_LIMIT_BYTES",
    "HARD_FILE_LIMIT_BYTES",
    "ROLE_BADGES",
    "RoleError",
    "RoleFacts",
    "RoleService",
    "badge_for",
    "human_size",
    "max_file_bytes",
]
