"""Recording operational events — never letting a log line break the caller.

Every hook in the codebase (user upserts, plan activation, quota consumption,
wallet deposits …) goes through :meth:`EventLogService.record`, which:

* no-ops while the ``LOGS`` feature flag is off;
* resolves ``{who}`` in the summary to ``@username [id]`` in one lookup;
* swallows every failure — an observability feature may never take down the
  business flow it observes;
* hands the row to :mod:`apps.logs.channel` for best-effort channel dispatch.
"""

from __future__ import annotations

import logging

from .models import EventLog

logger = logging.getLogger(__name__)

#: Refusals per user per local day before a ``quota_exceeded`` event is
#: escalated from ``warning`` to ``alert`` (an abuse signal in the channel).
ABUSE_THRESHOLD = 5


class EventLogService:
    """Persist one operational event and (optionally) mirror it to the channel."""

    @staticmethod
    def who(user_id: str, platform: str | None = None) -> str:
        """Return a display handle for messages: ``@username [id]``.

        Args:
            user_id: Platform user id.
            platform: Platform name (defaults to the active platform).

        Returns:
            ``@username [id]`` when a username is known, otherwise ``[id]``;
            ``"—"`` for an empty id.
        """
        if not str(user_id):
            return "—"
        username = ""
        try:
            from apps.core.permissions import default_platform
            from apps.users.models import UserProfile

            profile = UserProfile.objects.filter(
                platform=(platform or default_platform()),
                user_id=str(user_id),
            ).first()
            if profile is not None:
                username = str(profile.username or "")
        except Exception:  # pragma: no cover - profile table missing/migrating
            logger.debug("Could not resolve username for %s", user_id, exc_info=True)
        handle = f"@{username}" if username else ""
        return f"{handle} [{user_id}]" if handle else f"[{user_id}]"

    @staticmethod
    def record(
        *,
        event: str,
        summary: str,
        user_id: str = "",
        platform: str | None = None,
        username: str = "",
        severity: str = EventLog.SEVERITY_INFO,
        detail: dict | None = None,
        ref_kind: str = "",
        ref_id: str = "",
        dispatch: bool = True,
    ) -> EventLog | None:
        """Store one event (and mirror it to the log channel when enabled).

        The summary may contain the literal ``{who}`` placeholder; it is
        replaced here with ``@username [id]`` using the same lookup that
        fills the ``username`` column, so callers never query twice.

        Args:
            event: Event id (``EventLog.USER_JOINED``, …).
            summary: Persian message, optionally carrying ``{who}``.
            user_id: Subject platform user id.
            platform: Platform name (defaults to the active platform).
            username: Known ``@username`` (skips the profile lookup).
            severity: ``info`` / ``warning`` / ``alert``.
            detail: Extra machine context stored as JSON.
            ref_kind: Optional subject kind (``topup``, ``coupon``, …).
            ref_id: Optional subject id inside ``ref_kind``.
            dispatch: Whether the channel copy should be attempted.

        Returns:
            The created :class:`~apps.logs.models.EventLog`, or ``None``
            when the flag is off or the write failed (never raises).
        """
        try:
            from config.feature_flags import FEATURE_FLAGS

            if not FEATURE_FLAGS["LOGS"]:
                return None
            from apps.core.permissions import default_platform

            resolved_platform = platform or default_platform()
            name = str(username or "")
            if not name and str(user_id):
                name = EventLogService._username_for(str(user_id), resolved_platform)
            handle = f"@{name}" if name else ""
            who = f"{handle} [{user_id}]" if handle else (f"[{user_id}]" if user_id else "—")
            row = EventLog.objects.create(
                event=str(event)[:40],
                severity=str(severity or EventLog.SEVERITY_INFO)[:16],
                platform=str(resolved_platform)[:50],
                user_id=str(user_id)[:191],
                username=name[:150],
                summary=str(summary).replace("{who}", who),
                detail=dict(detail or {}),
                ref_kind=str(ref_kind)[:32],
                ref_id=str(ref_id)[:191],
            )
        except Exception:  # pragma: no cover - logging must never break a flow
            logger.exception("Could not record event %s", event)
            return None
        if dispatch:
            try:
                from . import channel

                channel.send_event(row)
            except Exception:  # pragma: no cover - dispatch already guards itself
                logger.exception("Channel dispatch failed for event %s", event)
        return row

    @staticmethod
    def today_count(*, event: str, user_id: str, platform: str | None = None) -> int:
        """Count today's rows of one event for one user (abuse thresholding).

        Args:
            event: Event id to count.
            user_id: Subject platform user id.
            platform: Platform name (defaults to the active platform).

        Returns:
            Number of matching rows created since local midnight; ``0`` when
            the table or flag is unavailable (fail-open: no escalation).
        """
        try:
            from django.utils import timezone

            from apps.core.permissions import default_platform

            return EventLog.objects.filter(
                event=event,
                user_id=str(user_id),
                platform=(platform or default_platform()),
                created_at__date=timezone.localdate(),
            ).count()
        except Exception:  # pragma: no cover - never break the caller
            logger.debug("Could not count events for %s", user_id, exc_info=True)
            return 0

    @staticmethod
    def _username_for(user_id: str, platform: str) -> str:
        """Return the stored ``@username`` (without ``@``) for a user id.

        Args:
            user_id: Platform user id.
            platform: Platform name.

        Returns:
            The username, or ``""`` when unknown.
        """
        try:
            from apps.users.models import UserProfile

            profile = UserProfile.objects.filter(platform=platform, user_id=user_id).first()
            return str(profile.username or "") if profile is not None else ""
        except Exception:  # pragma: no cover - profile table missing/migrating
            logger.debug("Could not resolve username for %s", user_id, exc_info=True)
            return ""


__all__ = ["ABUSE_THRESHOLD", "EventLogService"]
