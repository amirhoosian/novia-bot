"""AI usage accounting + tier quotas (flag ``AI_QUOTAS``).

Every AI Gateway interaction that carries a user is recorded here with its
**exact** input/output token counts (:class:`~apps.ai.models.AIUsage`), and
the same rows answer the two questions the bot must never get wrong:

* *may this user spend more tokens right now?* — :func:`ensure_quota` checks
  the daily and the monthly window before the provider is called;
* *what did the whole platform spend?* — :func:`admin_stats` feeds the
  ``📊 آمار و گزارشات`` section of the inline super-admin panel.

Quota tiers (in tokens, ``0`` = unlimited):

1. the user's **plan** wins: ``plan.quotas["ai_tokens_per_day"]`` and
   ``plan.quotas["ai_tokens_per_month"]`` are read through
   :class:`apps.billing.services.QuotaService`, so an admin can tune any tier
   without a deploy;
2. otherwise a subscriber falls back to ``AI_TOKENS_PER_DAY_PAID`` /
   ``AI_TOKENS_PER_MONTH_PAID``;
3. everybody else (no active subscription) to ``AI_TOKENS_PER_DAY_FREE`` /
   ``AI_TOKENS_PER_MONTH_FREE``.

The owner is never refused (:func:`apps.core.permissions.is_main_admin`), but
their calls are still recorded — the panel reports the truth either way.
"""

from __future__ import annotations

import logging
from datetime import datetime, time

from django.conf import settings
from django.db.models import Sum
from django.utils import timezone

from config.feature_flags import FEATURE_FLAGS

from .models import AIUsage

logger = logging.getLogger(__name__)

#: Persian refusal shown when the daily window is spent.
DAILY_MESSAGE = (
    "⛔️ سقف توکن هوش مصنوعی امروز شما تمام شده است.\n"
    "فردا دوباره تلاش کنید یا پلن بالاتر بگیرید."
)

#: Persian refusal shown when the monthly window is spent.
MONTHLY_MESSAGE = (
    "⛔️ سقف توکن ماهانه هوش مصنوعی این اشتراک تمام شده است.\n"
    "پلن بالاتر بگیرید یا تا پایان دوره صبر کنید."
)


class AIQuotaError(Exception):
    """Raised when a user has spent their daily or monthly token budget."""


def _int(value: object) -> int:
    """Coerce a settings/plan value to a non-negative int.

    Args:
        value: Raw value (``None``, ``""`` or a number).

    Returns:
        The parsed integer, ``0`` for anything unusable (``0`` = unlimited).
    """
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
    """Return the ``(daily, monthly)`` token ceiling of one user, in tokens.

    Args:
        user_id: Platform user id.
        platform: Platform name (defaults to the active platform).

    Returns:
        ``(daily, monthly)``; ``0`` in either slot means unlimited. Fails
        open on a storage problem: a broken lookup must never lock a user
        out of the assistant.
    """
    try:
        from apps.billing.services import QuotaService

        quotas = QuotaService.plan_quotas(user_id=user_id, platform=platform)
        daily = _int(quotas.get("ai_tokens_per_day"))
        monthly = _int(quotas.get("ai_tokens_per_month"))
    except Exception:  # pragma: no cover - quota lookup must never break a call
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
    """Return whether the user holds a valid (paid-tier) subscription.

    Args:
        user_id: Platform user id.
        platform: Platform name.

    Returns:
        ``True`` when a live subscription row exists.
    """
    try:
        from apps.subscriptions.services import SubscriptionService

        return SubscriptionService.current(user_id=user_id, platform=platform) is not None
    except Exception:  # pragma: no cover - fail to the free tier, never raise
        return False


def tokens_since(*, user_id: str, since: datetime, platform: str | None = None) -> int:
    """Sum the tokens one user spent since an instant.

    Args:
        user_id: Platform user id.
        since: Datetime lower bound (inclusive).
        platform: Optional platform filter (the same numeric id can exist on
            two platforms).

    Returns:
        Total tokens (input + output) recorded in the window.
    """
    rows = AIUsage.objects.filter(user_id=str(user_id), created_at__gte=since)
    if platform:
        rows = rows.filter(platform=platform)
    used = rows.aggregate(total=Sum("total_tokens"))["total"] or 0
    return int(used)


def _local_midnight() -> datetime:
    """Return an aware datetime for the start of the current local day.

    Returns:
        ``00:00`` today in the project time zone (``USE_TZ``-aware), so the
        quota windows never pass a naive datetime into a query.
    """
    return timezone.make_aware(datetime.combine(timezone.localdate(), time.min))


def tokens_today(*, user_id: str, platform: str | None = None) -> int:
    """Tokens one user spent since local midnight.

    Args:
        user_id: Platform user id.
        platform: Platform name.

    Returns:
        Today's token total.
    """
    return tokens_since(user_id=user_id, platform=platform, since=_local_midnight())


def tokens_this_month(*, user_id: str, platform: str | None = None) -> int:
    """Tokens one user spent in the current calendar month.

    Args:
        user_id: Platform user id.
        platform: Platform name.

    Returns:
        The month-to-date token total.
    """
    first_of_month = timezone.localdate().replace(day=1)
    midnight = timezone.make_aware(datetime.combine(first_of_month, time.min))
    return tokens_since(user_id=user_id, platform=platform, since=midnight)


def ensure_quota(*, user_id: str, platform: str | None = None) -> None:
    """Refuse the call when the daily or monthly window is already spent.

    Args:
        user_id: Platform user id.
        platform: Platform name.

    Raises:
        AIQuotaError: When either window is exhausted; the Persian message
            names the window that blocked the call.
    """
    if not FEATURE_FLAGS["AI_QUOTAS"] or not user_id:
        return
    from apps.core.permissions import is_main_admin

    if is_main_admin(str(user_id), platform):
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
    """Persist the exact token cost of one completed gateway call.

    Args:
        user_id: Platform user id (an empty id records nothing).
        platform: Platform name.
        feature: Surface that made the call (``ask`` / ``summarize`` /
            ``translate`` / ``webapp_ask``).
        model: Provider model that answered.
        usage: The provider's ``usage`` payload (``prompt_tokens`` /
            ``completion_tokens`` / ``total_tokens``); a missing payload is
            stored as zeros so the row count still matches the call count.

    Returns:
        The stored row, or ``None`` when the feature is off, the actor is
        unknown or the write failed (accounting never breaks a call).
    """
    if not FEATURE_FLAGS["AI_QUOTAS"] or not user_id:
        return None
    payload = usage or {}
    prompt = _int(payload.get("prompt_tokens"))
    completion = _int(payload.get("completion_tokens"))
    total = _int(payload.get("total_tokens")) or prompt + completion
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
    except Exception:  # pragma: no cover - accounting must never break a call
        logger.exception("Could not record AI usage for %s:%s", platform, user_id)
        return None


def admin_stats() -> dict:
    """Aggregate the token metrics the ``#/admin`` Stats section renders.

    Returns:
        ``{"tokens_today", "tokens_month", "prompt_today",
        "completion_today", "calls_today", "calls_month", "users_today",
        "top_users"}`` where ``top_users`` is a list of
        ``{"user_id", "tokens"}`` for today's five heaviest spenders.
    """
    today = _local_midnight()
    month = timezone.make_aware(datetime.combine(timezone.localdate().replace(day=1), time.min))
    day = AIUsage.objects.filter(created_at__gte=today)
    month_rows = AIUsage.objects.filter(created_at__gte=month)
    top = day.values("user_id").annotate(tokens=Sum("total_tokens")).order_by("-tokens")[:5]
    return {
        "tokens_today": int(day.aggregate(total=Sum("total_tokens"))["total"] or 0),
        "tokens_month": int(month_rows.aggregate(total=Sum("total_tokens"))["total"] or 0),
        "prompt_today": int(day.aggregate(total=Sum("prompt_tokens"))["total"] or 0),
        "completion_today": int(day.aggregate(total=Sum("completion_tokens"))["total"] or 0),
        "calls_today": int(day.count()),
        "calls_month": int(month_rows.count()),
        "users_today": int(day.values("user_id").distinct().count()),
        "top_users": [
            {"user_id": str(row["user_id"]), "tokens": int(row["tokens"] or 0)} for row in top
        ],
    }


__all__ = [
    "AIQuotaError",
    "DAILY_MESSAGE",
    "MONTHLY_MESSAGE",
    "admin_stats",
    "ensure_quota",
    "limits",
    "record",
    "tokens_since",
    "tokens_this_month",
    "tokens_today",
]
