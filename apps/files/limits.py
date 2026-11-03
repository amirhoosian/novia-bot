"""Server-side file size ceilings for the free file-processing pipeline."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from django.utils import timezone

from apps.ai.special_ai import SPECIAL_FILE_MAX_BYTES
from apps.core.system_config import LIMITS_DEFAULTS

# Compatibility name retained for callers that imported the former constant.
# The ordinary/basic ceiling is now 10 MiB and is configurable at runtime.
STANDARD_FILE_MAX_BYTES = LIMITS_DEFAULTS["max_file_bytes_free"]

logger = logging.getLogger(__name__)

#: Far-future sentinel stored when elevated access is granted with no expiry.
#: ``special_file_expires_at is None`` always means revoked / inactive.
_NO_EXPIRY = datetime(9999, 1, 1, tzinfo=UTC)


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
        otherwise the configured basic ceiling (10 MiB by default).
    """
    if user_id and has_elevated_file_access(user_id=user_id, platform=platform):
        return SPECIAL_FILE_MAX_BYTES
    try:
        from apps.core.system_config import service_limits

        configured = int(service_limits().get("max_file_bytes_free", 0) or 0)
        if configured > 0:
            return configured
    except Exception:  # pragma: no cover - config is fail-safe
        logger.debug("Basic file limit lookup failed", exc_info=True)
    return STANDARD_FILE_MAX_BYTES


def size_limit_message(size: int, limit: int) -> str:
    """Build the bilingual server-side oversized-file message.

    Args:
        size: Actual or declared file size in bytes.
        limit: Maximum accepted size in bytes.

    Returns:
        A clear Persian and English rejection message.
    """
    return (
        "❌ حجم فایل بیش از حد مجاز است "
        f"({human_size(size)} > {human_size(limit)}).\n"
        f"حداکثر اندازه فایل / Maximum allowed file size: {human_size(limit)}."
    )


def human_size(num_bytes: int) -> str:
    """Render a byte count in a compact bilingual-safe unit string."""
    value = float(num_bytes)
    units = ("بایت", "کیلوبایت", "مگابایت", "گیگابایت")
    for unit in units:
        if value < 1024 or unit == units[-1]:
            rendered = f"{value:.0f}" if value >= 10 or value.is_integer() else f"{value:.1f}"
            return f"{rendered} {unit}"
        value /= 1024
    return f"{num_bytes} بایت"  # pragma: no cover - unreachable


__all__ = [
    "SPECIAL_FILE_MAX_BYTES",
    "STANDARD_FILE_MAX_BYTES",
    "effective_max_file_bytes",
    "has_elevated_file_access",
    "size_limit_message",
    "no_expiry_sentinel",
]
