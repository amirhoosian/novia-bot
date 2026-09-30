"""Keeping :class:`~apps.users.models.UserProfile` up to date."""

from __future__ import annotations

import logging
from typing import Any

from .models import UserProfile

logger = logging.getLogger(__name__)


def upsert_from_update(sender: Any, platform: str = "telegram", when=None) -> UserProfile | None:
    """Create or refresh a profile from a platform update's ``from`` block.

    Args:
        sender: The update's ``from``/``sender`` object, or ``None``.
        platform: Platform name.
        when: Timestamp of the update.

    Returns:
        The stored :class:`UserProfile`, or ``None`` when the update carried no
        usable id (e.g. channel posts).
    """
    if not isinstance(sender, dict):
        return None
    raw_id = sender.get("id")
    if raw_id in (None, ""):
        return None

    values = {
        "username": str(sender.get("username") or "")[:128],
        "first_name": str(sender.get("first_name") or "")[:128],
        "last_name": str(sender.get("last_name") or "")[:128],
        "language_code": str(sender.get("language_code") or "")[:16],
        "is_premium": bool(sender.get("is_premium", False)),
    }
    if when is not None:
        values["last_seen_at"] = when

    profile, created = UserProfile.objects.update_or_create(
        platform=platform,
        user_id=str(raw_id),
        defaults=values,
    )
    logger.debug(
        "%s profile %s for %s", "created" if created else "updated", profile.pk, profile.user_id
    )
    return profile
