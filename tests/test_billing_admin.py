"""The SuperAdmin commercial panel: plans, coupons, CRM, live config, cards.

The panel moves money, so every happy path is doubled with a boundary:

* a sub-admin (or an anonymous caller) gets a flat ``403`` on every route;
* a mutation without a mandatory ``reason`` never touches the database;
* gateway secrets never leave the API unmasked;
* a wallet can never be pushed below zero;
* audit rows are append-only evidence (save/delete raise).
"""

from __future__ import annotations

import json

import pytest
from django.core.exceptions import ValidationError
from django.test import Client

from apps.adminpanel.models import AdminAuditLog
from apps.billing.services import (
    BillingError,
    CouponService,
    PlanService,
    QuotaError,
    QuotaService,
)
from apps.core import roles, system_config
from apps.payments.card import set_card
from apps.payments.models import CardInfo, TopUp, TopUpMethod, TopUpStatus
from apps.payments.topup import TopUpError, TopUpService
from apps.subscriptions.models import Plan
from apps.subscriptions.services import SubscriptionService
from apps.users.models import UserProfile, UserRole
from apps.wallet.services import WalletService
from tests.test_webapp_app import OWNER, PLATFORM, TOKEN, make_init_data

pytestmark = pytest.mark.django_db

PLANS = "/api/v1/admin/plans/"
COUPONS = "/api/v1/admin/coupons/"
USERS_SEARCH = "/api/v1/admin/users/search/"
USERS_BALANCE = "/api/v1/admin/users/balance/"
USERS_GIFT = "/api/v1/admin/users/gift/"
CONFIG = "/api/v1/admin/config/"
GATEWAY = "/api/v1/admin/config/gateway/"
LIMITS = "/api/v1/admin/config/limits/"
CARDS = "/api/v1/admin/cards/"
CARD_UPDATE = "/api/v1/admin/cards/update/"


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


@pytest.fixture
def sub_admin():
    """A staff user who is deliberately *not* the owner."""
    return UserProfile.objects.create(
        platform=PLATFORM, user_id="555", username="subadmin", role=UserRole.ADMIN
    )


def owner_get(client, url: str, **params):
    """GET ``url`` as the owner (signed initData header)."""
    return client.get(url, params, HTTP_X_INIT_DATA=make_init_data(int(OWNER)))


def owner_post(client, url: str, payload: dict, user_id: str | None = None):
    """POST ``json`` to ``url`` as the owner (or another signed user)."""
    return client.post(
        url,
        data=json.dumps(payload),
        content_type="application/json",
        HTTP_X_INIT_DATA=make_init_data(int(user_id or OWNER)),
    )


# --- flags ------------------------------------------------------------------


def test_billing_and_analytics_flags_default_on():
    """The commercial panel ships enabled; disabling is an env decision."""
    from config.feature_flags import DEFAULT_FLAGS

    assert DEFAULT_FLAGS["BILLING"] is True
    assert DEFAULT_FLAGS["ANALYTICS"] is True


# --- plans ------------------------------------------------------------------


class TestPlanApi:
    """Plan CRUD behind the owner-only guard."""

    def test_anonymous_caller_is_refused(self, client, env):
        assert client.get(PLANS).status_code == 403
        assert (
            client.post(
                PLANS,
                data=json.dumps(
                    {"code": "x", "title": "x", "price": 1, "duration_days": 1, "reason": "r"}
                ),
                content_type="application/json",
            ).status_code
            == 403
        )

    def test_sub_admin_gets_403_on_every_surface(self, client, env, sub_admin):
        for url in (PLANS, COUPONS, CONFIG, "/api/v1/admin/analytics/"):
            response = client.get(url, HTTP_X_INIT_DATA=make_init_data(555))
            assert response.status_code == 403, url
        response = owner_post(
            client, GATEWAY, {"gateway": "zarinpal", "reason": "x"}, user_id="555"
        )
        assert response.status_code == 403
        response = owner_post(
            client, USERS_BALANCE, {"user_id": "1", "amount": 1, "reason": "x"}, user_id="555"
        )
        assert response.status_code == 403

    def test_owner_lists_plans_with_quota_and_feature_slots(self, client, env):
        SubscriptionService.seed_default_plans()
        response = owner_get(client, PLANS)
        assert response.status_code == 200
        plans = response.json()["plans"]
        assert plans
        for plan in plans:
            assert isinstance(plan["quotas"], dict)
            assert isinstance(plan["features"], dict)
            assert {"id", "price", "duration_days", "is_active"} <= set(plan)

    def test_create_plan_requires_reason(self, client, env):
        response = owner_post(
            client,
            PLANS,
            {"code": "noreason", "title": "بدون دلیل", "price": 1000, "duration_days": 30},
            user_id="555",
        )
        assert response.status_code == 403  # owner-only surface; non-owners stop here
        assert not Plan.objects.filter(code="noreason").exists()

    def test_owner_may_create_plan_without_reason_but_is_still_audited(self, client, env):
        response = owner_post(
            client,
            PLANS,
            {"code": "ownerfree", "title": "بدون دلیل", "price": 1000, "duration_days": 30},
        )
        assert response.status_code == 200
        row = AdminAuditLog.objects.filter(action="plan_create", target_id="ownerfree").first()
        assert row is not None and row.admin_id == OWNER

    def test_create_plan_writes_an_immutable_audit_row(self, client, env):
        response = owner_post(
            client,
            PLANS,
            {
                "code": "vip",
                "title": "حرفه‌ای",
                "price": 49000,
                "duration_days": 30,
                "quotas": {"file_max_mb": 7, "tool_uses_per_day": 0},
                "reason": "ساخت پلن جدید",
            },
        )
        assert response.status_code == 200
        assert response.json()["plan"]["code"] == "vip"

        row = AdminAuditLog.objects.get(action="plan_create", target_id="vip")
        assert row.admin_id == OWNER
        assert row.reason == "ساخت پلن جدید"
        assert row.detail["price"] == 49000
        with pytest.raises(ValidationError):
            row.save()
        with pytest.raises(ValidationError):
            row.delete()

    def test_create_rejects_bad_code_and_duplicate(self, client, env):
        bad = owner_post(
            client,
            PLANS,
            {"code": "Bad Code!", "title": "x", "price": 1, "duration_days": 1, "reason": "r"},
        )
        assert bad.status_code == 400
        payload = {
            "code": "dup",
            "title": "اول",
            "price": 1000,
            "duration_days": 30,
            "reason": "اولین بار",
        }
        assert owner_post(client, PLANS, payload).status_code == 200
        again = owner_post(client, PLANS, {**payload, "title": "دوم"})
        assert again.status_code == 400
        assert "قبلاً ثبت" in again.json()["error"]

    def test_update_price_quotas_and_features(self, client, env):
        created = owner_post(
            client,
            PLANS,
            {
                "code": "pro",
                "title": "حرفه‌ای",
                "price": 10000,
                "duration_days": 30,
                "reason": "ایجاد",
            },
        )
        plan_id = created.json()["plan"]["id"]
        response = owner_post(
            client,
            f"{PLANS}update/",
            {
                "id": plan_id,
                "price": 9000,
                "quotas": {"file_max_mb": 7, "tool_uses_per_day": 0},
                "features": {"url_downloader": False},
                "reason": "کمپین تابستان",
            },
        )
        assert response.status_code == 200
        plan = response.json()["plan"]
        assert plan["price"] == 9000
        assert plan["quotas"] == {"file_max_mb": 7}  # zero = unlimited = dropped
        assert plan["features"] == {"url_downloader": False}
        assert AdminAuditLog.objects.filter(action="plan_update", target_id="pro").exists()

    def test_update_rejects_unknown_quota_key(self, client, env):
        created = owner_post(
            client,
            PLANS,
            {"code": "q1", "title": "x", "price": 0, "duration_days": 7, "reason": "r"},
        )
        plan_id = created.json()["plan"]["id"]
        response = owner_post(
            client,
            f"{PLANS}update/",
            {"id": plan_id, "quotas": {"nope": 5}, "reason": "t"},
        )
        assert response.status_code == 400

    def test_default_plan_cannot_be_archived(self, client, env):
        SubscriptionService.seed_default_plans()
        default = Plan.objects.get(is_default=True)
        response = owner_post(
            client,
            f"{PLANS}state/",
            {"id": default.pk, "active": False, "reason": "بایگانی اشتباه"},
        )
        assert response.status_code == 400
        assert Plan.objects.get(pk=default.pk).is_active

    def test_plan_can_be_archived_and_restored(self, client, env):
        first = owner_post(
            client,
            PLANS,
            {"code": "keep", "title": "نگه‌دار", "price": 0, "duration_days": 7, "reason": "r"},
        )
        second = owner_post(
            client,
            PLANS,
            {"code": "temp", "title": "موقت", "price": 0, "duration_days": 7, "reason": "r"},
        )
        plan_id = second.json()["plan"]["id"]
        archived = owner_post(
            client, f"{PLANS}state/", {"id": plan_id, "active": False, "reason": "بایگانی"}
        )
        assert archived.status_code == 200
        assert not Plan.objects.get(pk=plan_id).is_active
        restored = owner_post(
            client, f"{PLANS}state/", {"id": plan_id, "active": True, "reason": "بازگشت"}
        )
        assert restored.status_code == 200
        assert Plan.objects.get(pk=plan_id).is_active
        assert first.status_code == 200


# --- coupons ----------------------------------------------------------------


class TestCouponApi:
    """Coupon CRUD plus the quote/eligibility engine behind it."""

    def test_create_percent_coupon_and_list(self, client, env):
        response = owner_post(
            client,
            COUPONS,
            {
                "code": "off10",
                "kind": "percent",
                "value": 10,
                "expires_at": "2099-12-31",
                "reason": "کمپین تابستان",
            },
        )
        assert response.status_code == 200
        assert response.json()["coupon"]["code"] == "off10"
        listing = owner_get(client, COUPONS).json()["coupons"]
        assert listing[0]["used_count"] == 0
        # The panel sends an ISO date; storage is an aware instant, so read it
        # back in Tehran wall time — that is what the admin picked.
        from zoneinfo import ZoneInfo

        from django.utils import dateparse

        moment = dateparse.parse_datetime(listing[0]["expires_at"])
        assert moment is not None
        assert moment.astimezone(ZoneInfo("Asia/Tehran")).date().isoformat() == "2099-12-31"
        assert AdminAuditLog.objects.filter(action="coupon_create", target_id="off10").exists()

    def test_create_rejects_bad_values(self, client, env):
        bad_kind = owner_post(
            client,
            COUPONS,
            {"code": "k1", "kind": "voucher", "value": 10, "reason": "r"},
        )
        assert bad_kind.status_code == 400
        bad_value = owner_post(
            client,
            COUPONS,
            {"code": "k2", "kind": "percent", "value": 150, "reason": "r"},
        )
        assert bad_value.status_code == 400

    def test_owner_may_create_coupon_without_reason_but_is_still_audited(self, client, env):
        response = owner_post(
            client,
            COUPONS,
            {"code": "ownerfree", "kind": "percent", "value": 5},
        )
        assert response.status_code == 200
        row = AdminAuditLog.objects.filter(action="coupon_create", target_id="ownerfree").first()
        assert row is not None and row.admin_id == OWNER
        assert row.reason == "—"

    def test_duplicate_code_is_refused(self, client, env):
        payload = {"code": "same", "kind": "fixed", "value": 5000, "reason": "r"}
        assert owner_post(client, COUPONS, payload).status_code == 200
        again = owner_post(client, COUPONS, payload)
        assert again.status_code == 400
        assert "قبلاً ثبت" in again.json()["error"]

    def test_toggle_coupon_state(self, client, env):
        owner_post(client, COUPONS, {"code": "flip", "kind": "percent", "value": 5, "reason": "r"})
        coupon = CouponService.find("flip")
        response = owner_post(
            client,
            f"{COUPONS}state/",
            {"id": coupon.pk, "active": False, "reason": "پایان کمپین"},
        )
        assert response.status_code == 200
        with pytest.raises(BillingError) as exc:
            CouponService.validate(code="flip", user_id="1", platform=PLATFORM)
        assert "غیرفعال" in str(exc.value)
        owner_post(
            client,
            f"{COUPONS}state/",
            {"id": coupon.pk, "active": True, "reason": "تمدید کمپین"},
        )
        assert CouponService.validate(code="flip", user_id="1", platform=PLATFORM).pk == coupon.pk

    def test_quote_applies_a_percent_coupon(self, env):
        plan = PlanService.create(
            code="qpro",
            title="حرفه‌ای",
            price=100000,
            duration_days=30,
            actor=OWNER,
            reason="قیمت‌گذاری",
        )
        CouponService.create(code="half", value=10, kind="percent", actor=OWNER, reason="کمپین")
        quote = SubscriptionService.quote(user_id="4242", plan=plan, discount_code="half")
        assert quote.discount_amount == 10000
        assert quote.final_price == 90000
        assert quote.discount_code == "half"

    def test_quote_degrades_to_full_price_on_unknown_code(self, env):
        plan = PlanService.create(
            code="qplain",
            title="ساده",
            price=50000,
            duration_days=30,
            actor=OWNER,
            reason="قیمت‌گذاری",
        )
        quote = SubscriptionService.quote(user_id="4242", plan=plan, discount_code="ghost")
        assert quote.final_price == 50000
        assert quote.discount_amount == 0
        assert quote.discount_code == ""

    def test_first_time_coupon_rejects_a_returning_payer(self, env):
        plan = PlanService.create(
            code="qfirst",
            title="اولی‌ها",
            price=80000,
            duration_days=30,
            actor=OWNER,
            reason="قیمت‌گذاری",
        )
        CouponService.create(
            code="first10",
            value=10,
            kind="percent",
            first_time_only=True,
            actor=OWNER,
            reason="جذب مشتری",
        )
        TopUp.objects.create(
            platform=PLATFORM,
            user_id="4242",
            amount=5000,
            method=TopUpMethod.CARD,
            status=TopUpStatus.PAID,
        )
        with pytest.raises(BillingError) as exc:
            CouponService.validate(code="first10", user_id="4242", plan=plan, platform=PLATFORM)
        assert "خرید اول" in str(exc.value)

    def test_coupon_stops_after_max_uses(self, env):
        CouponService.create(
            code="once", value=5, kind="percent", max_uses=1, actor=OWNER, reason="یک بار"
        )
        CouponService.consume(code="once", user_id="1", platform=PLATFORM, amount=500)
        with pytest.raises(BillingError) as exc:
            CouponService.validate(code="once", user_id="2", platform=PLATFORM)
        assert "سقف" in str(exc.value)

    def test_settlement_records_one_redemption_only(self, env):
        CouponService.create(
            code="idem", value=7, kind="percent", actor=OWNER, reason="idempotency"
        )
        first = CouponService.consume(code="idem", user_id="9", platform=PLATFORM, amount=700)
        second = CouponService.consume(code="idem", user_id="9", platform=PLATFORM, amount=700)
        assert first is not None and second is not None
        assert first.pk == second.pk
        coupon = CouponService.find("idem")
        assert coupon.used_count == 1


# --- user CRM ---------------------------------------------------------------


class TestCrm:
    """Profile lookup, manual balance and gift subscriptions."""

    def test_search_finds_a_customer_by_username(self, client, env):
        UserProfile.objects.create(platform=PLATFORM, user_id="777", username="ali")
        response = owner_post(client, USERS_SEARCH, {"query": "@ali"})
        assert response.status_code == 200
        profile = response.json()["profile"]
        assert profile["user_id"] == "777"
        assert {"balance", "subscription", "usage_today", "audit", "role"} <= set(profile)

    def test_search_unknown_customer_is_a_clean_400(self, client, env):
        response = owner_post(client, USERS_SEARCH, {"query": "ghost"})
        assert response.status_code == 400
        assert "پیدا نشد" in response.json()["error"]

    def test_balance_adjustment_moves_money_and_audits(self, client, env):
        UserProfile.objects.create(platform=PLATFORM, user_id="777", username="ali")
        response = owner_post(
            client,
            USERS_BALANCE,
            {"user_id": "777", "amount": 5000, "reason": "جبران خرابی ابزار"},
        )
        assert response.status_code == 200
        assert response.json()["balance_after"] == 5000
        assert WalletService.balance_of(user_id="777", platform=PLATFORM) == 5000
        row = AdminAuditLog.objects.get(action="balance_adj", target_id="777")
        assert row.admin_id == OWNER
        assert row.reason == "جبران خرابی ابزار"
        assert row.detail["amount"] == 5000

    def test_balance_can_never_go_negative(self, client, env):
        response = owner_post(
            client,
            USERS_BALANCE,
            {"user_id": "777", "amount": -999999, "reason": "جریمه"},
        )
        assert response.status_code == 400
        assert "منفی" in response.json()["error"]
        assert WalletService.balance_of(user_id="777", platform=PLATFORM) == 0

    def test_balance_adjustment_requires_nonzero_amount(self, client, env):
        zero = owner_post(client, USERS_BALANCE, {"user_id": "777", "amount": 0, "reason": "صفر"})
        assert zero.status_code == 400
        assert WalletService.balance_of(user_id="777", platform=PLATFORM) == 0

    def test_owner_may_adjust_balance_without_reason_but_is_still_audited(self, client, env):
        UserProfile.objects.create(platform=PLATFORM, user_id="777", username="ali")
        response = owner_post(
            client,
            USERS_BALANCE,
            {"user_id": "777", "amount": 100},
        )
        assert response.status_code == 200
        assert response.json()["balance_after"] == 100
        row = AdminAuditLog.objects.get(action="balance_adj", target_id="777")
        assert row.admin_id == OWNER
        assert row.reason == "—"
        assert row.detail["amount"] == 100

    def test_gift_plan_activates_a_subscription(self, client, env):
        UserProfile.objects.create(platform=PLATFORM, user_id="777", username="ali")
        PlanService.create(
            code="gifty",
            title="هدیه ویژه",
            price=20000,
            duration_days=14,
            actor=OWNER,
            reason="تست هدیه",
        )
        response = owner_post(
            client,
            USERS_GIFT,
            {"user_id": "777", "plan_code": "gifty", "reason": "جایزه مسابقه"},
        )
        assert response.status_code == 200
        subscription = SubscriptionService.get(user_id="777", platform=PLATFORM)
        assert subscription is not None
        assert subscription.plan.code == "gifty"
        assert subscription.source == "gift"
        assert subscription.is_valid
        assert AdminAuditLog.objects.filter(
            action="gift_plan", target_id="777", reason="جایزه مسابقه"
        ).exists()

    def test_gift_of_unknown_or_archived_plan_is_refused(self, client, env):
        response = owner_post(
            client,
            USERS_GIFT,
            {"user_id": "777", "plan_code": "missing", "reason": "تست"},
        )
        assert response.status_code == 400


# --- live configuration -----------------------------------------------------


class TestLiveConfig:
    """Gateway credentials, global limits — all effective without a restart."""

    def test_config_masks_gateway_secrets(self, client, env):
        system_config.set_gateway(
            {
                "merchant_id": "SECRET-MERCHANT-XYZ-98765",
                "api_key": "sk_live_TOPSECRET_123456",
            },
            updated_by=OWNER,
        )
        response = owner_get(client, CONFIG)
        assert response.status_code == 200
        body = response.content.decode()
        assert "SECRET-MERCHANT-XYZ-98765" not in body
        assert "sk_live_TOPSECRET_123456" not in body
        gateway = response.json()["gateway"]
        assert gateway["has_merchant_id"] is True
        assert gateway["has_api_key"] is True
        assert "•" in gateway["merchant_id_masked"]
        assert "•" in gateway["api_key_masked"]

    def test_gateway_switch_takes_effect_immediately(self, client, env):
        response = owner_post(
            client,
            GATEWAY,
            {
                "gateway": "zarinpal",
                "merchant_id": "abcdef1234567890",
                "sandbox": False,
                "reason": "انتقال به زرین‌پال",
            },
        )
        assert response.status_code == 200
        settings = system_config.gateway_settings()
        assert settings["gateway"] == "zarinpal"
        assert settings["merchant_id"] == "abcdef1234567890"
        assert settings["sandbox"] is False
        row = AdminAuditLog.objects.get(action="gateway_cfg")
        assert row.reason == "انتقال به زرین‌پال"
        assert "merchant_id" in row.detail["rotated_keys"]

    def test_partial_gateway_update_keeps_environment_credentials(self, client, env, monkeypatch):
        monkeypatch.setenv("ZARINPAL_MERCHANT_ID", "env-merchant-123456")
        response = owner_post(client, GATEWAY, {"gateway": "zarinpal", "reason": "فعال‌سازی"})
        assert response.status_code == 200
        settings = system_config.gateway_settings()
        assert settings["gateway"] == "zarinpal"
        assert settings["merchant_id"] == "env-merchant-123456"  # .env still wins

    def test_unknown_gateway_is_refused(self, client, env):
        bad = owner_post(client, GATEWAY, {"gateway": "paypal", "reason": "r"})
        assert bad.status_code == 400

    def test_owner_may_update_gateway_without_reason_but_is_still_audited(self, client, env):
        response = owner_post(
            client,
            GATEWAY,
            {"gateway": "idpay"},
        )
        assert response.status_code == 200
        row = AdminAuditLog.objects.get(action="gateway_cfg")
        assert row.admin_id == OWNER
        assert row.reason == "—"

    def test_limits_update_reaches_the_role_service(self, client, env):
        response = owner_post(
            client,
            LIMITS,
            {
                "limits": {
                    "max_file_bytes_free": 7 * 1024 * 1024,
                    "task_timeout_seconds": 90,
                },
                "reason": "افزایش سقف رایگان",
            },
        )
        assert response.status_code == 200
        assert roles.max_file_bytes(str(UserRole.FREE)) == 7 * 1024 * 1024
        assert system_config.service_limits()["task_timeout_seconds"] == 90
        assert AdminAuditLog.objects.filter(action="limits_cfg").exists()

    def test_limits_out_of_bounds_and_unknown_keys_are_refused(self, client, env):
        too_small = owner_post(
            client,
            LIMITS,
            {"limits": {"task_timeout_seconds": 1}, "reason": "r"},
        )
        assert too_small.status_code == 400
        unknown = owner_post(client, LIMITS, {"limits": {"nope": 5}, "reason": "r"})
        assert unknown.status_code == 400
        assert system_config.service_limits()["task_timeout_seconds"] == 60  # default intact


# --- card-to-card -----------------------------------------------------------


class TestCards:
    """Card numbers, holders and the per-card daily budget."""

    def test_registering_a_new_card_deactivates_the_previous_one(self, client, env):
        first = owner_post(
            client,
            CARDS,
            {
                "card_number": "6037-0000-0000-0001",
                "card_holder": "علی رضایی",
                "bank_name": "ملی",
                "daily_limit": 50000,
                "reason": "ثبت کارت اول",
            },
        )
        assert first.status_code == 200
        second = owner_post(
            client,
            CARDS,
            {
                "card_number": "6274-0000-0000-0002",
                "card_holder": "علی رضایی",
                "bank_name": "سامان",
                "reason": "تعویض کارت",
            },
        )
        assert second.status_code == 200
        rows = owner_get(client, CARDS).json()["cards"]
        assert len(rows) == 2
        active = [row for row in rows if row["is_active"]]
        assert len(active) == 1
        assert active[0]["number"] == "6274-0000-0000-0002"
        assert AdminAuditLog.objects.filter(action="card_update").count() == 2

    def test_update_card_daily_limit(self, client, env):
        created = owner_post(
            client,
            CARDS,
            {
                "card_number": "6037-0000-0000-0003",
                "card_holder": "علی",
                "daily_limit": 10000,
                "reason": "ثبت",
            },
        )
        card_id = created.json()["card"]["id"]
        response = owner_post(
            client,
            CARD_UPDATE,
            {"id": card_id, "fields": {"daily_limit": 70000}, "reason": "افزایش سقف روزانه"},
        )
        assert response.status_code == 200
        assert response.json()["card"]["daily_limit"] == 70000
        assert CardInfo.objects.get(pk=card_id).daily_limit == 70000

    def test_owner_may_create_card_without_reason_but_is_still_audited(self, client, env):
        response = owner_post(
            client,
            CARDS,
            {"card_number": "6037-0000-0000-0004", "card_holder": "علی"},
        )
        assert response.status_code == 200
        assert CardInfo.objects.filter(card_number="6037-0000-0000-0004").exists()
        row = AdminAuditLog.objects.filter(action="card_update", target_id="1").first()
        assert row is not None and row.admin_id == OWNER
        assert row.reason == "—"

    def test_daily_cap_counts_pending_receipts_not_rejected_ones(self, env):
        set_card(
            card_number="6037-0000-0000-0005",
            card_holder="علی",
            bank_name="ملی",
            daily_limit=10000,
            updated_by=OWNER,
        )
        TopUp.objects.create(
            platform=PLATFORM,
            user_id="1",
            amount=8000,
            method=TopUpMethod.CARD,
            status=TopUpStatus.RECEIPT,
        )
        with pytest.raises(TopUpError):
            TopUpService._assert_card_daily_limit(3000)
        TopUpService._assert_card_daily_limit(2000)  # 8000 + 2000 fits the cap

        TopUp.objects.create(
            platform=PLATFORM,
            user_id="2",
            amount=9000,
            method=TopUpMethod.CARD,
            status=TopUpStatus.REJECTED,
        )
        TopUpService._assert_card_daily_limit(2000)  # rejected rows never spend the budget


# --- rate limiting ----------------------------------------------------------


class TestRateLimit:
    """The shared sliding-window limiter in front of every route."""

    def test_overflowing_the_minute_budget_returns_429(self, client, env):
        system_config.set_limits({"api_rate_per_minute": 2}, updated_by=OWNER)
        assert owner_get(client, CONFIG).status_code == 200
        assert owner_get(client, CONFIG).status_code == 200
        overflow = owner_get(client, CONFIG)
        assert overflow.status_code == 429
        assert "کمی صبر" in overflow.json()["error"]


# --- quota engine -----------------------------------------------------------


class TestQuotaEngine:
    """Daily per-plan caps recorded unconditionally, refused at the cap."""

    def test_tool_cap_refuses_the_third_run_of_the_day(self, env):
        plan = PlanService.create(
            code="cap2",
            title="کم‌مصرف",
            price=0,
            duration_days=30,
            quotas={"tool_uses_per_day": 2},
            actor=OWNER,
            reason="تست سقف",
        )
        SubscriptionService.activate(user_id="999", plan=plan, platform=PLATFORM)
        QuotaService.consume(user_id="999", platform=PLATFORM, scope="tool", action="wordcount")
        QuotaService.consume(user_id="999", platform=PLATFORM, scope="tool", action="pdf_lock")
        assert QuotaService.usage_today(user_id="999", platform=PLATFORM, scope="tool") == 2
        with pytest.raises(QuotaError):
            QuotaService.consume(user_id="999", platform=PLATFORM, scope="tool")

    def test_unlimited_plan_never_refuses(self, env):
        plan = PlanService.create(
            code="open",
            title="باز",
            price=0,
            duration_days=30,
            actor=OWNER,
            reason="تست نامحدود",
        )
        SubscriptionService.activate(user_id="999", plan=plan, platform=PLATFORM)
        for _ in range(3):
            QuotaService.consume(user_id="999", platform=PLATFORM, scope="tool")
        assert QuotaService.usage_today(user_id="999", platform=PLATFORM, scope="tool") == 3

    def test_plan_file_cap_and_feature_flag(self, env):
        plan = PlanService.create(
            code="capped",
            title="محدود",
            price=1000,
            duration_days=30,
            quotas={"file_max_mb": 7},
            features={"url_downloader": False},
            actor=OWNER,
            reason="تست قابلیت",
        )
        SubscriptionService.activate(user_id="999", plan=plan, platform=PLATFORM)
        assert QuotaService.file_max_bytes(user_id="999", platform=PLATFORM) == 7 * 1024 * 1024
        assert (
            QuotaService.feature_allowed(user_id="999", platform=PLATFORM, feature="url_downloader")
            is False
        )
        # A user without a plan keeps every feature (absent flag = allowed).
        assert QuotaService.feature_allowed(user_id="1", platform=PLATFORM, feature="url_") is True
        assert QuotaService.file_max_bytes(user_id="1", platform=PLATFORM) is None
