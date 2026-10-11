"""Admin-facing AI usage aggregates for the ``#/admin`` Stats section."""

from __future__ import annotations

from datetime import datetime, time

from django.db.models import Sum
from django.utils import timezone

from .models import AIUsage


def _local_midnight() -> datetime:
    """Return an aware datetime for the start of the current local day."""
    return timezone.make_aware(datetime.combine(timezone.localdate(), time.min))


def admin_stats() -> dict:
    """Aggregate the token metrics the ``#/admin`` Stats section renders.

    Returns:
        ``{"tokens_today", "tokens_month", "prompt_today",
        "completion_today", "calls_today", "calls_month", "users_today",
        "top_users"}`` where ``top_users`` is a list of
        ``{"user_id", "tokens"}`` for today's five heaviest spenders.
    """
    today = _local_midnight()
    month = timezone.make_aware(
        datetime.combine(timezone.localdate().replace(day=1), time.min)
    )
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


__all__ = ["admin_stats"]
