"""Financial and consumption metrics for the SuperAdmin dashboard.

Everything is computed from rows the app already writes — no extra
warehouse:

* **revenue** merges paid wallet top-ups, paid Bale invoices and approved
  card receipts into one daily series (weekly/monthly charts are just
  different ``days`` windows);
* **success ratios** come from the top-up lifecycle (``paid`` vs
  ``rejected``/``expired``);
* **ARPU** is revenue over the customer base;
* **consumption** counts the :class:`~apps.billing.models.ToolUsage` rows the
  quota hooks record, so PDF lock, steganography and the remote downloader
  show up as themselves.

CSV export turns any of those into an Excel-friendly file.
"""

from __future__ import annotations

import csv
import io
import logging
from datetime import timedelta
from typing import Any

from django.db.models import Count
from django.utils import timezone

logger = logging.getLogger(__name__)

#: Accepted CSV metrics → (slug, header row).
EXPORT_METRICS: dict[str, tuple[str, list[str]]] = {
    "revenue": (
        "revenue_daily",
        ["date", "revenue_rials", "topup_revenue_rials", "plan_revenue_rials"],
    ),
    "topups": (
        "topups_log",
        ["id", "platform", "user_id", "amount_rials", "method", "status", "created_at"],
    ),
    "tools": ("tool_usage", ["scope", "action", "uses", "distinct_users"]),
}


class AnalyticsError(Exception):
    """Raised when a report cannot be produced."""


def _day_key(value) -> str:
    """Return an ISO date for a datetime (local timezone) or date."""
    if value is None:
        return ""
    try:
        from datetime import date as date_type

        if isinstance(value, date_type):
            return value.isoformat()
        return timezone.localtime(value).date().isoformat()
    except Exception:  # pragma: no cover - defensive
        return str(value)[:10]


def _series(dates: list[str], field: str, rows: list[tuple[str, int]]) -> list[dict]:
    """Assemble one chart series over ``dates``.

    Args:
        dates: ISO dates to fill (ascending).
        field: Key to expose on each point.
        rows: ``(iso_date, value)`` pairs.

    Returns:
        ``[{"date": …, field: value}, …]`` with zero-filled gaps.
    """
    totals: dict[str, int] = dict.fromkeys(dates, 0)
    for day, value in rows:
        if day in totals:
            totals[day] += int(value)
    return [{"date": day, field: totals[day]} for day in dates]


class AnalyticsService:
    """Read-only reporting over payments, users and tool usage."""

    # --- financial ---

    @staticmethod
    def revenue(days: int = 30) -> dict[str, Any]:
        """Return the daily revenue series and its totals.

        Args:
            days: Window size in days (7 = weekly, 30 = monthly).

        Returns:
            Dict with ``revenue_by_day``, ``revenue_total``, split by source,
            plus ARPU and top-up success ratios.
        """
        from apps.payments.models import (
            Payment,
            PaymentRequest,
            PaymentRequestStatus,
            TopUp,
            TopUpStatus,
        )
        from apps.users.models import UserProfile

        days = max(1, min(int(days), 365))
        today = timezone.localdate()
        start = today - timedelta(days=days - 1)
        dates = [(start + timedelta(days=offset)).isoformat() for offset in range(days)]
        date_set = set(dates)

        topups = list(
            TopUp.objects.filter(status=TopUpStatus.PAID, paid_at__isnull=False).values_list(
                "paid_at", "amount"
            )
        )
        invoices = list(
            Payment.objects.filter(status="paid", paid_at__isnull=False).values_list(
                "paid_at", "amount"
            )
        )
        receipts = list(
            PaymentRequest.objects.filter(
                status=PaymentRequestStatus.APPROVED, reviewed_at__isnull=False
            ).values_list("reviewed_at", "amount")
        )

        topup_series = [
            (day, amount) for when, amount in topups if (day := _day_key(when)) in date_set
        ]
        invoice_series = [
            (day, amount) for when, amount in invoices if (day := _day_key(when)) in date_set
        ]
        receipt_series = [
            (day, amount) for when, amount in receipts if (day := _day_key(when)) in date_set
        ]

        by_day = []
        for point in _series(dates, "revenue", topup_series + invoice_series + receipt_series):
            day = point["date"]
            by_day.append(
                {
                    "date": day,
                    "revenue": point["revenue"],
                    "topup_revenue": sum(v for d, v in topup_series if d == day),
                    "plan_revenue": sum(v for d, v in invoice_series + receipt_series if d == day),
                }
            )

        paid = TopUp.objects.filter(status=TopUpStatus.PAID).count()
        failed = TopUp.objects.filter(
            status__in=[TopUpStatus.REJECTED, TopUpStatus.EXPIRED]
        ).count()
        decided = paid + failed
        total_users = UserProfile.objects.count()
        revenue_total = sum(int(row[1]) for row in topups + invoices + receipts)
        paying = set()
        for row in TopUp.objects.filter(status=TopUpStatus.PAID).values_list("platform", "user_id"):
            paying.add(row)
        for row in PaymentRequest.objects.filter(status=PaymentRequestStatus.APPROVED).values_list(
            "platform", "user_id"
        ):
            paying.add(row)

        return {
            "days": days,
            "revenue_by_day": by_day,
            "revenue_total": revenue_total,
            "revenue_topups": sum(int(row[1]) for row in topups),
            "revenue_plans": sum(int(row[1]) for row in invoices + receipts),
            "topups": {
                "paid": paid,
                "failed": failed,
                "pending": TopUp.objects.filter(
                    status__in=[TopUpStatus.PENDING, TopUpStatus.RECEIPT]
                ).count(),
                "success_rate": round(paid / decided, 3) if decided else None,
            },
            "total_users": total_users,
            "paying_users": len(paying),
            "arpu": round(revenue_total / total_users, 1) if total_users else 0.0,
            "arpu_paying": (round(revenue_total / len(paying), 1) if paying else 0.0),
            "new_users": UserProfile.objects.filter(first_seen_at__date__gte=start).count(),
        }

    # --- consumption ---

    @staticmethod
    def consumption(days: int = 30) -> dict[str, Any]:
        """Return the most-used tools and download counts for the window.

        Args:
            days: Window size in days.

        Returns:
            Dict with ``top_tools`` (scope, action, uses, users) and totals.
        """
        from apps.billing.models import ToolUsage

        days = max(1, min(int(days), 365))
        start = timezone.localdate() - timedelta(days=days - 1)
        rows = (
            ToolUsage.objects.filter(created_at__date__gte=start)
            .values("scope", "action")
            .annotate(uses=Count("id"), users=Count("user_id", distinct=True))
        )
        tools = sorted(
            (
                {
                    "scope": row["scope"],
                    "action": row["action"] or "-",
                    "uses": int(row["uses"]),
                    "users": int(row["users"]),
                }
                for row in rows
            ),
            key=lambda item: item["uses"],
            reverse=True,
        )
        total = sum(item["uses"] for item in tools)
        downloads = sum(item["uses"] for item in tools if item["scope"] == "download")
        return {
            "days": days,
            "top_tools": tools[:20],
            "total_operations": total,
            "downloads": downloads,
            "tool_operations": total - downloads,
        }

    @staticmethod
    def overview(days: int = 30) -> dict[str, Any]:
        """Return the whole dashboard payload in one call.

        Args:
            days: Window size in days.

        Returns:
            ``{generated_at, financial, consumption, live}``.
        """
        from apps.billing.models import Coupon
        from apps.payments.models import (
            PaymentRequest,
            PaymentRequestStatus,
            TopUp,
            TopUpStatus,
        )
        from apps.subscriptions.models import Subscription

        now = timezone.now()
        return {
            "generated_at": now.isoformat(),
            "financial": AnalyticsService.revenue(days=days),
            "consumption": AnalyticsService.consumption(days=days),
            "live": {
                "active_subscriptions": Subscription.objects.filter(
                    is_active=True, expires_at__gt=now
                ).count(),
                "pending_topups": TopUp.objects.filter(
                    status__in=[TopUpStatus.PENDING, TopUpStatus.RECEIPT]
                ).count(),
                "pending_receipts": PaymentRequest.objects.filter(
                    status=PaymentRequestStatus.PENDING
                ).count(),
                "active_coupons": Coupon.objects.filter(is_active=True).count(),
            },
        }

    # --- export ---

    @staticmethod
    def export_csv(metric: str) -> tuple[str, str]:
        """Render one report as CSV.

        Args:
            metric: One of :data:`EXPORT_METRICS`.

        Returns:
            ``(filename, csv_text)``.

        Raises:
            AnalyticsError: For an unknown metric.
        """
        key = str(metric or "").strip().lower()
        if key not in EXPORT_METRICS:
            raise AnalyticsError(
                f"گزارش ناشناخته: {metric}. مجاز: {', '.join(sorted(EXPORT_METRICS))}"
            )
        slug, header = EXPORT_METRICS[key]
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(header)
        if key == "revenue":
            for point in AnalyticsService.revenue(days=365)["revenue_by_day"]:
                writer.writerow(
                    [
                        point["date"],
                        point["revenue"],
                        point["topup_revenue"],
                        point["plan_revenue"],
                    ]
                )
        elif key == "topups":
            from apps.payments.models import TopUp

            for row in TopUp.objects.order_by("-created_at")[:5000]:
                writer.writerow(
                    [
                        row.pk,
                        row.platform,
                        row.user_id,
                        int(row.amount),
                        row.method,
                        row.status,
                        row.created_at.isoformat(),
                    ]
                )
        else:  # tools
            for item in AnalyticsService.consumption(days=365)["top_tools"]:
                writer.writerow([item["scope"], item["action"], item["uses"], item["users"]])
        # BOM: Excel opens UTF-8 CSVs as plain text without it.
        text = "\ufeff" + buffer.getvalue()
        today = timezone.localdate().isoformat()
        return f"{slug}_{today}.csv", text


__all__ = ["EXPORT_METRICS", "AnalyticsError", "AnalyticsService"]
