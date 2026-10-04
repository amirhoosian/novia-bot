"""Sliding-window per-user rate limiting (flag ``RATE_LIMITING``).

One limiter in front of the three surfaces a single user can flood:

``webhook``
    Every update a user sends through the platform webhook — checked in
    :meth:`apps.bridge.views.BasePlatformWebhookAPIView._dispatch` right after
    the actor is known.
``ai``
    Every AI Gateway call (``/ask``, ``/summarize``, ``/translate``, the Mini
    App ask) — checked in :func:`apps.ai.services.chat`.
``file``
    Every file/text tool run — checked in ``apps.files.commands``.

Storage is **process-local** (a ``dict`` of deques guarded by a lock), which is
exactly what a sliding window needs and what the admin API limiter already
does: no cache backend, no Redis, nothing that fails open because a cache went
away. Gunicorn runs several workers, so the real ceiling is ``limit ×
workers`` — still bounded, which is the point of the throttle.

The throttle answer is never an error page: the user gets the one Persian
notice (:data:`NOTICE`) in their private message, and the webhook answers
``429`` so the platform knows the update was refused (it retries later, which
is what a transient throttle wants).

Every function is a no-op while ``FEATURE_RATE_LIMITING`` is off, and the
owner (``OWNER_ID`` / ``*_ADMIN_USER_ID``) is never throttled.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass

from django.conf import settings

from config.feature_flags import FEATURE_FLAGS

#: The single Persian throttle notice (webhook, AI and file tools).
NOTICE = "⚠️ تعداد درخواست‌های شما بیش از حد مجاز است. لطفاً چند لحظه صبر کنید."

#: How long the notice is suppressed for one key after it was shown, so a
#: flood cannot turn into a flood *of* the notice itself (seconds).
NOTICE_COOLDOWN = 60.0

#: Scopes that have settings entries (scope → settings attribute names).
_SCOPE_LIMITS: dict[str, tuple[str, ...]] = {
    "webhook": ("RATE_LIMIT_PER_MIN", "RATE_LIMIT_PER_HOUR"),
    "ai": ("AI_RATE_LIMIT_PER_MIN",),
    "file": ("FILE_RATE_LIMIT_PER_MIN",),
}

#: Window length (seconds) of each settings attribute above.
_SCOPE_WINDOWS: dict[str, float] = {
    "RATE_LIMIT_PER_MIN": 60.0,
    "RATE_LIMIT_PER_HOUR": 3600.0,
    "AI_RATE_LIMIT_PER_MIN": 60.0,
    "FILE_RATE_LIMIT_PER_MIN": 60.0,
}


@dataclass(frozen=True)
class Decision:
    """Outcome of one throttled attempt.

    Attributes:
        allowed: ``False`` when the key has spent its window.
        retry_after: Seconds until the window frees up (``0.0`` when the
            attempt was allowed).
    """

    allowed: bool
    retry_after: float = 0.0


class SlidingWindowLimiter:
    """Per-key sliding windows with a de-duplicated notice channel."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}
        self._noticed: dict[str, float] = {}

    def _windows(self, scope: str) -> list[tuple[str, int, float]]:
        """Resolve ``scope`` into ``(settings name, limit, seconds)`` triples.

        Args:
            scope: Scope name (``webhook`` / ``ai`` / ``file``).

        Returns:
            One entry per configured window; an unknown scope yields ``[]``
            (never throttled — a typo must not lock the bot up).
        """
        resolved: list[tuple[str, int, float]] = []
        for attr in _SCOPE_LIMITS.get(scope, ()):
            limit = int(getattr(settings, attr, 0) or 0)
            if limit <= 0:
                continue
            resolved.append((attr, limit, _SCOPE_WINDOWS[attr]))
        return resolved

    def check(self, scope: str, key: str) -> Decision:
        """Consume one slot for ``key`` and report whether it may proceed.

        Args:
            scope: Scope name (``webhook`` / ``ai`` / ``file``).
            key: Stable identity, normally ``"<platform>:<user_id>"``.

        Returns:
            A :class:`Decision`; ``allowed=False`` also carries the seconds
            until the window frees up.
        """
        windows = self._windows(scope)
        if not windows:
            return Decision(True)
        now = time.monotonic()
        with self._lock:
            for attr, limit, seconds in windows:
                bucket = f"{scope}:{key}:{attr}"
                hits = self._hits.setdefault(bucket, deque())
                while hits and now - hits[0] >= seconds:
                    hits.popleft()
                if len(hits) >= limit:
                    oldest = hits[0] if hits else now
                    return Decision(False, max(1.0, seconds - (now - oldest)))
                hits.append(now)
        return Decision(True)

    def notice_due(self, scope: str, key: str) -> bool:
        """Return whether the throttle notice may be sent for this key now.

        The first refusal inside a cooldown period answers ``True`` and marks
        the key, so a user hammering the endpoint is told once instead of once
        per request.

        Args:
            scope: Scope name.
            key: Stable identity (``"<platform>:<user_id>"``).

        Returns:
            ``True`` when the caller should send :data:`NOTICE`.
        """
        token = f"{scope}:{key}"
        now = time.monotonic()
        with self._lock:
            last = self._noticed.get(token, 0.0)
            if now - last < NOTICE_COOLDOWN:
                return False
            self._noticed[token] = now
            return True

    def reset(self) -> None:
        """Forget every hit and notice marker (tests / manual resets)."""
        with self._lock:
            self._hits.clear()
            self._noticed.clear()


#: Process-wide limiter instance.
LIMITER = SlidingWindowLimiter()


def key_for(platform: str, user_id: str) -> str:
    """Build the canonical limiter key.

    Args:
        platform: Platform name.
        user_id: Actor id.

    Returns:
        ``"<platform>:<user_id>"``, or ``""`` when the actor is unknown.
    """
    if not user_id:
        return ""
    return f"{platform or 'unknown'}:{user_id}"


def is_exempt(key: str) -> bool:
    """Return whether the key's actor is above the throttle (the owner).

    Args:
        key: Limiter key (``"<platform>:<user_id>"``).

    Returns:
        ``True`` for the main admin (``OWNER_ID`` / ``*_ADMIN_USER_ID``).
    """
    platform, _, user_id = key.partition(":")
    if not user_id:
        return False
    try:
        from apps.core.permissions import is_main_admin

        return is_main_admin(user_id, platform or None)
    except Exception:  # pragma: no cover - a broken lookup must never throttle the owner
        return False


def check(scope: str, key: str) -> Decision:
    """Record one attempt for ``key`` (no-op while the flag is off).

    Args:
        scope: ``webhook`` / ``ai`` / ``file``.
        key: ``"<platform>:<user_id>"``.

    Returns:
        The :class:`Decision`; the owner, an unknown key and a disabled flag
        are always allowed.
    """
    if not FEATURE_FLAGS["RATE_LIMITING"] or not key:
        return Decision(True)
    if is_exempt(key):
        return Decision(True)
    return LIMITER.check(scope, key)


def notice_due(scope: str, key: str) -> bool:
    """Whether :data:`NOTICE` should be sent for a refused key right now.

    Args:
        scope: ``webhook`` / ``ai`` / ``file``.
        key: ``"<platform>:<user_id>"``.

    Returns:
        ``True`` at most once per :data:`NOTICE_COOLDOWN` per key.
    """
    if not FEATURE_FLAGS["RATE_LIMITING"]:
        return False
    return LIMITER.notice_due(scope, key)


def reset() -> None:
    """Clear every window and notice marker (used by the test suite)."""
    LIMITER.reset()


__all__ = [
    "Decision",
    "LIMITER",
    "NOTICE",
    "NOTICE_COOLDOWN",
    "SlidingWindowLimiter",
    "check",
    "is_exempt",
    "key_for",
    "notice_due",
    "reset",
]
