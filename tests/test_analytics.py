"""Dashboard reporting: revenue, ratios, tool consumption and CSV export.

The analytics surface is read-only and owner-only. The tests prove the
numbers are actually wired to the rows the app writes (a paid top-up shows
up in revenue, a ToolUsage row shows up in the tool chart) and that the CSV
export carries the promised headers.
"""

from __future__ import annotations

import pytest
from django.test import Client
from django.utils import timezone

from apps.billing.models import ToolUsage
from apps.payments.models import TopUp, TopUpMethod, TopUpStatus
from apps.users.models import UserProfile
from tests.test_webapp_app import OWNER, PLATFORM, TOKEN, make_init_data

pytestmark = pytest.mark.django_db

ANALYTICS = "/api/v1/admin/analytics/"
EXPORT = "/api/v1/admin/analytics/export/"


@pytest.fixture(autouse=True)
def clean_rate_limits():
    """The admin limiter is per-process — keep every test independent."""
    from apps.adminpanel.webapi import reset_rate_limits

    reset_rate_limits()
    yield
    reset_rate_limits()


@pytest.fixture
def env(monkeypatch):
    """Pin platform, owner id and bot token for signed admin requests."""
    monkeypatch.setenv("ACTIVE_PLATFORM", PLATFORM)
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    return TOKEN


@pytest.fixture
def client():
    """A Django test client."""
    return Client()


def owner_get(client, url: str, **params):
    """GET ``url`` as the owner (signed initData header)."""
    return client.get(url, params, HTTP_X_INIT_DATA=make_init_data(int(OWNER)))


# --- dashboard --------------------------------------------------------------


class TestAnalyticsApi:
    """``/api/v1/admin/analytics/``."""

    def test_owner_gets_the_full_dashboard_shape(self, client, env):
        response = owner_get(client, ANALYTICS, days=7)
        assert response.status_code == 200
        data = response.json()
        assert data["ok"] is True
        assert len(data["financial"]["revenue_by_day"]) == 7
        assert {"revenue_total", "arpu", "paying_users", "topups"} <= set(data["financial"])
        assert {"top_tools", "total_operations"} <= set(data["consumption"])
        assert {
            "active_subscriptions",
            "pending_topups",
            "pending_receipts",
            "active_coupons",
        } <= set(data["live"])

    def test_paid_top_up_lands_in_revenue_and_ratios(self, client, env):
        UserProfile.objects.create(platform=PLATFORM, user_id="9", username="payer")
        TopUp.objects.create(
            platform=PLATFORM,
            user_id="9",
            amount=25000,
            method=TopUpMethod.CARD,
            status=TopUpStatus.PAID,
            paid_at=timezone.now(),
        )
        TopUp.objects.create(
            platform=PLATFORM,
            user_id="10",
            amount=25000,
            method=TopUpMethod.CARD,
            status=TopUpStatus.REJECTED,
        )
        financial = owner_get(client, ANALYTICS, days=30).json()["financial"]
        assert financial["revenue_total"] >= 25000
        assert financial["topups"]["paid"] >= 1
        assert financial["topups"]["failed"] >= 1
        assert financial["topups"]["success_rate"] is not None
        assert financial["paying_users"] >= 1

    def test_tool_usage_rows_power_the_consumption_chart(self, client, env):
        for _ in range(2):
            ToolUsage.objects.create(
                platform=PLATFORM,
                user_id="9",
                scope="tool",
                action="pdf_lock",
            )
        ToolUsage.objects.create(
            platform=PLATFORM,
            user_id="9",
            scope="download",
            action="remote_download",
        )
        consumption = owner_get(client, ANALYTICS, days=30).json()["consumption"]
        actions = {row["action"]: row for row in consumption["top_tools"]}
        assert actions["pdf_lock"]["uses"] == 2
        assert actions["pdf_lock"]["users"] == 1
        assert consumption["downloads"] == 1
        assert consumption["total_operations"] == 3

    def test_non_numeric_window_is_refused(self, client, env):
        response = owner_get(client, ANALYTICS, days="yesterday")
        assert response.status_code == 400
        assert response.json()["ok"] is False

    def test_sub_admin_and_anonymous_are_refused(self, client, env):
        assert client.get(ANALYTICS).status_code == 403
        assert client.get(ANALYTICS, HTTP_X_INIT_DATA=make_init_data(555)).status_code == 403


# --- CSV export -------------------------------------------------------------


class TestCsvExport:
    """``/api/v1/admin/analytics/export/``."""

    def test_revenue_csv_carries_its_header_and_attachment(self, client, env):
        response = owner_get(client, EXPORT, metric="revenue")
        assert response.status_code == 200
        assert response["Content-Type"].startswith("text/csv")
        assert "attachment" in response["Content-Disposition"]
        assert response["Content-Disposition"].endswith('.csv"')
        text = response.content.decode("utf-8-sig")  # strip the Excel BOM
        header = text.splitlines()[0]
        assert header == "date,revenue_rials,topup_revenue_rials,plan_revenue_rials"
        # One row per day of the 365-day export window.
        assert len(text.splitlines()) >= 366

    def test_topups_csv_lists_the_rows(self, client, env):
        TopUp.objects.create(
            platform=PLATFORM,
            user_id="9",
            amount=7000,
            method=TopUpMethod.CARD,
            status=TopUpStatus.PAID,
        )
        text = owner_get(client, EXPORT, metric="topups").content.decode("utf-8-sig")
        assert text.splitlines()[0] == ("id,platform,user_id,amount_rials,method,status,created_at")
        assert any(",7000," in line for line in text.splitlines())

    def test_tools_csv_aggregates_usage(self, client, env):
        ToolUsage.objects.create(platform=PLATFORM, user_id="9", scope="tool", action="ocr")
        text = owner_get(client, EXPORT, metric="tools").content.decode("utf-8-sig")
        assert text.splitlines()[0] == "scope,action,uses,distinct_users"
        assert "tool,ocr,1,1" in text.splitlines()

    def test_unknown_metric_is_refused(self, client, env):
        response = owner_get(client, EXPORT, metric="everything")
        assert response.status_code == 400
        assert "ناشناخته" in response.json()["error"]


# --- flag sanity ------------------------------------------------------------


def test_analytics_flag_defaults_on():
    """ANALYTICS ships enabled; disabling is an env decision."""
    from config.feature_flags import DEFAULT_FLAGS

    assert DEFAULT_FLAGS["ANALYTICS"] is True
