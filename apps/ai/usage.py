"""AI usage accounting + tier quotas (flag ``AI_QUOTAS``).

``ensure_quota`` gates calls; ``record`` stores exact token counts. Special AI
is an independent entitlement — see :mod:`apps.ai.special_ai`.
"""

from __future__ import annotations

import logging
from datetime import datetime, time

from django.conf import settings
from django.db.models import Sum
from django.utils import timezone

from config.feature_flags import FEATURE_FLAGS

from .models import AIUsage
from .special_ai import (  # noqa: F401 — re-exported for callers
    SPECIAL_AI_EXHAUSTED_MESSAGE,
    SPECIAL_AI_EXPIRED_MESSAGE,
    SPECIAL_FILE_EXPIRED_MESSAGE,
    SPECIAL_FILE_MAX_BYTES,
    STANDARD_FILE_MAX_BYTES,
    consume_special_ai_allowance,
    has_active_special_ai,
)
from .stats import admin_stats

logger = logging.getLogger(__name__)

DAILY_MESSAGE = (
    "⛔️ سقف توکن هوش مصنوعی امروز شما تمام شده است.\n"
    "فردا دوباره تلاش کنید یا پلن بالاتر بگیرید."
)
MONTHLY_MESSAGE = (
    "⛔️ سقف توکن ماهانه هوش مصنوعی این اشتراک تمام شده است.\n"
    "پلن بالاتر بگیرید یا تا پایان دوره صبر کنید."
)


class AIQuotaError(Exception):
    """Raised when a user has spent their daily or monthly token budget."""


def _int(value: object) -> int:
    """Coerce a settings/plan value to a non-negative int (``0`` = unlimited)."""
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float):
        return max(0, int(value))
    if isinstance(value, str):
        try:
            return max(0, int(value.strip() or 0))
        except ValueError:
            return 0
    return 0


def limits(*, user_id: str, platform: str | None = None) -> tuple[int, int]:
    """Return the ``(daily, monthly)`` token ceiling (``0`` = unlimited)."""
    if not FEATURE_FLAGS["AI_QUOTAS"] or not user_id:
        return 0, 0
    try:
        from apps.billing.services import QuotaService

        quotas = QuotaService.plan_quotas(user_id=user_id, platform=platform)
        daily = _int(quotas.get("ai_tokens_per_day"))
        monthly = _int(quotas.get("ai_tokens_per_month"))
    except Exception:  # pragma: no cover
        logger.debug("Plan quota lookup failed for %s", user_id, exc_info=True)
        daily = monthly = 0
    if daily or monthly:
        return daily, monthly
    if _is_subscribed(user_id=user_id, platform=platform):
        return (
            _int(getattr(settings, "AI_TOKENS_PER_DAY_PAID", 0)),
            _int(getattr(settings, "AI_TOKENS_PER_MONTH_PAID", 0)),
        )
    return (
        _int(getattr(settings, "AI_TOKENS_PER_DAY_FREE", 0)),
        _int(getattr(settings, "AI_TOKENS_PER_MONTH_FREE", 0)),
    )


def _is_subscribed(*, user_id: str, platform: str | None = None) -> bool:
    """Return whether the user holds a valid (paid-tier) subscription."""
    try:
        from apps.subscriptions.services import SubscriptionService

        return SubscriptionService.current(user_id=user_id, platform=platform) is not None
    except Exception:  # pragma: no cover
        return False


def tokens_since(*, user_id: str, since: datetime, platform: str | None = None) -> int:
    """Sum the tokens one user spent since an instant."""
    rows = AIUsage.objects.filter(user_id=str(user_id), created_at__gte=since)
    if platform:
        rows = rows.filter(platform=platform)
    return int(rows.aggregate(total=Sum("total_tokens"))["total"] or 0)


def _local_midnight() -> datetime:
    """Aware datetime for the start of the current local day."""
    return timezone.make_aware(datetime.combine(timezone.localdate(), time.min))


def tokens_today(*, user_id: str, platform: str | None = None) -> int:
    """Tokens one user spent since local midnight."""
    return tokens_since(user_id=user_id, platform=platform, since=_local_midnight())


def tokens_this_month(*, user_id: str, platform: str | None = None) -> int:
    """Tokens one user spent in the current calendar month."""
    first_of_month = timezone.localdate().replace(day=1)
    midnight = timezone.make_aware(datetime.combine(first_of_month, time.min))
    return tokens_since(user_id=user_id, platform=platform, since=midnight)


def ensure_quota(*, user_id: str, platform: str | None = None) -> None:
    """Refuse the call when the daily or monthly window is already spent.

    Active Special AI (enabled, unexpired, allowance > 0) authorizes the call
    independently. Disabled / expired / exhausted Special AI falls through to
    free or paid checks — it never grants unrelated entitlements.

    Raises:
        AIQuotaError: When a free/paid window is exhausted.
    """
    if not FEATURE_FLAGS["AI_QUOTAS"] or not user_id:
        return
    from apps.core.permissions import is_main_admin

    if is_main_admin(str(user_id), platform):
        return
    if has_active_special_ai(user_id=user_id, platform=platform):
        return
    daily, monthly = limits(user_id=user_id, platform=platform)
    if daily and tokens_today(user_id=user_id, platform=platform) >= daily:
        raise AIQuotaError(DAILY_MESSAGE)
    if monthly and tokens_this_month(user_id=user_id, platform=platform) >= monthly:
        raise AIQuotaError(MONTHLY_MESSAGE)


def record(
    *,
    user_id: str,
    platform: str | None = None,
    feature: str = "ask",
    model: str = "",
    usage: dict | None = None,
) -> AIUsage | None:
    """Persist token cost and consume Special AI allowance when active."""
    if not FEATURE_FLAGS["AI_QUOTAS"] or not user_id:
        return None
    payload = usage or {}
    prompt = _int(payload.get("prompt_tokens"))
    completion = _int(payload.get("completion_tokens"))
    total = _int(payload.get("total_tokens")) or prompt + completion
    if total > 0:
        consume_special_ai_allowance(user_id=user_id, platform=platform, tokens=total)
    try:
        return AIUsage.objects.create(
            platform=(platform or "telegram"),
            user_id=str(user_id),
            feature=str(feature or "ask")[:32],
            model=str(model or "")[:64],
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=total,
        )
    except Exception:  # pragma: no cover
        logger.exception("Could not record AI usage for %s:%s", platform, user_id)
        return None


__all__ = [
    "AIQuotaError",
    "DAILY_MESSAGE",
    "MONTHLY_MESSAGE",
    "SPECIAL_AI_EXHAUSTED_MESSAGE",
    "SPECIAL_AI_EXPIRED_MESSAGE",
    "SPECIAL_FILE_EXPIRED_MESSAGE",
    "SPECIAL_FILE_MAX_BYTES",
    "STANDARD_FILE_MAX_BYTES",
    "admin_stats",
    "ensure_quota",
    "limits",
    "record",
    "tokens_since",
    "tokens_this_month",
    "tokens_today",
]
