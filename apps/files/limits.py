"""Server-side file size ceilings (standard vs elevated Special User)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone as dt_timezone

from django.utils import timezone

from apps.ai.special_ai import SPECIAL_FILE_MAX_BYTES, STANDARD_FILE_MAX_BYTES

logger = logging.getLogger(__name__)

#: Far-future sentinel stored when elevated access is granted with no expiry.
#: ``special_file_expires_at is None`` always means revoked / inactive.
_NO_EXPIRY = datetime(9999, 1, 1, tzinfo=dt_timezone.utc)


def no_expiry_sentinel():
    """Return the datetime stored for elevated file access without an end date."""
    return _NO_EXPIRY


def has_elevated_file_access(*, user_id: str, platform: str | None = None) -> bool:
    """Return whether the user currently holds elevated file access.

    Args:
        user_id: Platform user id.
        platform: Platform name.

    Returns:
        ``True`` when Special designation is active and
        ``special_file_expires_at`` is set and still in the future.
    """
    if not user_id:
        return False
    try:
        from apps.adminpanel.auth import AdminAuth

        identity = AdminAuth.resolve(
            user_id=str(user_id),
            platform=platform or "telegram",
        )
    except Exception:  # pragma: no cover
        logger.debug("Elevated file lookup failed for %s", user_id, exc_info=True)
        return False
    expires = identity.special_file_expires_at
    if not identity.is_special or expires is None:
        return False
    return expires > timezone.now()


def effective_max_file_bytes(*, user_id: str | None = None, platform: str | None = None) -> int:
    """Return the max upload size for this caller in bytes.

    Args:
        user_id: Platform user id (optional).
        platform: Platform name (optional).

    Returns:
        ``SPECIAL_FILE_MAX_BYTES`` (1 GiB) when elevated access is active,
        otherwise ``STANDARD_FILE_MAX_BYTES`` (100 MiB).
    """
    if user_id and has_elevated_file_access(user_id=user_id, platform=platform):
        return SPECIAL_FILE_MAX_BYTES
    return STANDARD_FILE_MAX_BYTES


__all__ = [
    "SPECIAL_FILE_MAX_BYTES",
    "STANDARD_FILE_MAX_BYTES",
    "effective_max_file_bytes",
    "has_elevated_file_access",
    "no_expiry_sentinel",
]
