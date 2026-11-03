"""Special AI entitlement — independent of free/paid subscription quotas.

Authorization and consumption for the admin-managed Special AI allowance.
Expiration is also enforced in :meth:`apps.adminpanel.auth.AdminAuth.resolve`.
"""

from __future__ import annotations

import logging

from django.db import transaction
from django.utils import timezone

from apps.core.system_config import LIMITS_DEFAULTS

logger = logging.getLogger(__name__)

#: Persian refusal when Special AI allowance is exhausted (informational).
SPECIAL_AI_EXHAUSTED_MESSAGE = (
    "⛔️ سهمیه هوش مصنوعی کاربر ویژه تمام شده است.\n"
    "برای ادامه استفاده، لطفاً اشتراک بگیرید یا از مدیر درخواست کنید."
)

#: Persian message when Special AI access has expired (informational).
SPECIAL_AI_EXPIRED_MESSAGE = (
    "⛔️ دسترسی هوش مصنوعی کاربر ویژه منقضی شده است.\n" "برای تمدید، با مدیر تماس بگیرید."
)

#: Persian message when elevated file access has expired.
SPECIAL_FILE_EXPIRED_MESSAGE = (
    "⛔️ دسترسی فایل ارتقایی کاربر ویژه منقضی شده است.\n" "حداکثر اندازه فایل پایه: ۱۰ مگابایت."
)

#: Basic file-processing ceiling (10 MiB by default; runtime-configurable).
STANDARD_FILE_MAX_BYTES = LIMITS_DEFAULTS["max_file_bytes_free"]

#: Maximum file size for Special Users with valid file entitlement (1 GiB).
SPECIAL_FILE_MAX_BYTES = 1024 * 1024 * 1024


def has_active_special_ai(*, user_id: str, platform: str | None = None) -> bool:
    """Return whether Special AI may authorize this call.

    Args:
        user_id: Platform user id.
        platform: Platform name.

    Returns:
        ``True`` when Special AI is enabled, unexpired, and has remaining
        allowance greater than zero. Lookup failures return ``False`` so the
        caller can fall through to free/paid checks.
    """
    if not user_id:
        return False
    try:
        from apps.adminpanel.auth import AdminAuth

        identity = AdminAuth.resolve(
            user_id=str(user_id),
            platform=platform or "telegram",
        )
    except Exception:  # pragma: no cover - never block free/paid on lookup errors
        logger.debug("Special AI lookup failed for %s", user_id, exc_info=True)
        return False
    return bool(identity.is_special_ai_enabled and int(identity.special_ai_allowance or 0) > 0)


def consume_special_ai_allowance(
    *,
    user_id: str,
    platform: str | None = None,
    tokens: int,
) -> bool:
    """Deduct tokens from Special AI allowance under a row lock.

    Args:
        user_id: Platform user id.
        platform: Platform name.
        tokens: Token count to consume (non-positive values are a no-op).

    Returns:
        ``True`` when allowance was deducted; ``False`` when the entitlement
        is inactive, expired, exhausted, or the profile is missing. Concurrent
        callers cannot drive the balance below zero.
    """
    if not user_id or tokens <= 0:
        return False
    plat = platform or "telegram"
    try:
        from apps.users.models import UserProfile

        with transaction.atomic():
            profile = (
                UserProfile.objects.select_for_update()
                .filter(platform=plat, user_id=str(user_id))
                .first()
            )
            if profile is None or not _profile_special_ai_active(profile):
                return False
            remaining = int(profile.special_ai_allowance or 0)
            if remaining <= 0:
                return False
            profile.special_ai_allowance = max(0, remaining - int(tokens))
            profile.save(update_fields=["special_ai_allowance"])
            return True
    except Exception:  # pragma: no cover - accounting must never break a call
        logger.debug("Special AI consume failed for %s", user_id, exc_info=True)
        return False


def _profile_special_ai_active(profile) -> bool:
    """Return whether a locked profile currently holds Special AI.

    Args:
        profile: A :class:`~apps.users.models.UserProfile` row.

    Returns:
        ``True`` when designation and AI entitlement are active and unexpired.
    """
    now = timezone.now()
    if not profile.is_special:
        return False
    if profile.special_expires_at is not None and profile.special_expires_at <= now:
        return False
    if not profile.is_special_ai_enabled:
        return False
    if profile.special_ai_expires_at is not None and profile.special_ai_expires_at <= now:
        return False
    return True


__all__ = [
    "SPECIAL_AI_EXHAUSTED_MESSAGE",
    "SPECIAL_AI_EXPIRED_MESSAGE",
    "SPECIAL_FILE_EXPIRED_MESSAGE",
    "STANDARD_FILE_MAX_BYTES",
    "SPECIAL_FILE_MAX_BYTES",
    "consume_special_ai_allowance",
    "has_active_special_ai",
]
