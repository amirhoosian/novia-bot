"""``/api/v1/admin/analytics/`` — SuperAdmin dashboards and CSV exports.

Both endpoints are owner-only (same guard as the rest of ``/api/v1/admin/``)
and read-only: the reporting code never mutates state, so a slow dashboard
can only ever cost time, never data.
"""

from __future__ import annotations

from django.http import HttpResponse
from rest_framework import permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from apps.adminpanel.webapi import superadmin_required
from apps.analytics.services import AnalyticsError, AnalyticsService


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_analytics(request, caller):
    """Revenue, ratios, ARPU and tool consumption for the given window.

    Query params:
        days: Window size (default 30; 7 = weekly, 30 = monthly view).
    """
    try:
        days = int(request.query_params.get("days", 30))
    except (TypeError, ValueError):
        return Response(
            {"ok": False, "error": "بازه زمانی باید عدد باشد."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    payload = AnalyticsService.overview(days=days)
    return Response({"ok": True, **payload})


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_analytics_export(request, caller):
    """Download one report as a UTF-8 CSV attachment.

    Query params:
        metric: ``revenue`` | ``topups`` | ``tools``.
    """
    metric = str(request.query_params.get("metric", "revenue"))
    try:
        filename, text = AnalyticsService.export_csv(metric)
    except AnalyticsError as exc:
        return Response({"ok": False, "error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    response = HttpResponse(text, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response
