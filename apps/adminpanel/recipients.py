"""Authorized administrator recipient resolution for operational notices."""

from __future__ import annotations

import os

from apps.core.permissions import main_admin_id


def authorized_admin_ids(platform: str, *permissions: str) -> list[str]:
    """Return unique active administrator ids holding one required permission.

    Args:
        platform: Platform whose admin records should be considered.
        permissions: Permission keys; the owner always qualifies.

    Returns:
        The configured owner followed by matching active administrator ids.
    """
    configured_owner = os.getenv(f"{platform.upper()}_ADMIN_USER_ID", "").strip()
    if not configured_owner or not configured_owner.lstrip("-").isdigit():
        return []
    recipients: list[str] = [str(main_admin_id(platform)).strip()]
    from .auth import AdminAuth
    from .models import AdminUser

    for user_id in AdminUser.objects.filter(platform=platform, is_active=True).values_list(
        "user_id", flat=True
    ):
        identity = AdminAuth.resolve(user_id=str(user_id), platform=platform)
        if identity.is_owner or identity.can_any(*permissions):
            value = str(user_id)
            if value.lstrip("-").isdigit() and value not in recipients:
                recipients.append(value)
    return recipients


__all__ = ["authorized_admin_ids"]
