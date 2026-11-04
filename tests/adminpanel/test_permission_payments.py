"""Ordinary payment-review permissions use the existing safe wallet workflow."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from apps.adminpanel.services import AdminService
from apps.payments.models import TopUp, TopUpStatus
from apps.payments.topup import TopUpService
from apps.wallet.services import WalletService

pytestmark = pytest.mark.django_db

OWNER = "1008962574"
ADMIN = "771301"
PLATFORM = "telegram"


@pytest.fixture
def env(monkeypatch):
    """Pin the owner for the isolated callback test."""
    monkeypatch.setenv("ACTIVE_PLATFORM", PLATFORM)
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)


def _receipt() -> TopUp:
    """Create a pending receipt top-up without contacting a platform."""
    return TopUp.objects.create(
        platform=PLATFORM,
        user_id="771399",
        amount=50_000,
        method="card",
        status=TopUpStatus.RECEIPT,
        receipt_image="topups/test-receipt.jpg",
    )


def test_default_admin_can_approve_topup_callback(env) -> None:
    AdminService.add_sub_admin(user_id=ADMIN, added_by=OWNER, permissions="", platform=PLATFORM)
    topup = _receipt()
    connector = MagicMock()

    with (
        patch("apps.payments.commands._connector", return_value=connector),
        patch("apps.payments.topup._notify"),
        patch("apps.adminpanel.restrictions.record_action"),
    ):
        from apps.payments.commands import handle_topup_decision

        handle_topup_decision(
            platform=PLATFORM,
            callback_data=f"top:ok:{topup.pk}",
            callback_query_id="cb",
            user_id=ADMIN,
            chat_id=ADMIN,
        )

    topup.refresh_from_db()
    assert topup.status == TopUpStatus.PAID
    assert WalletService.balance_of(user_id=topup.user_id, platform=PLATFORM) == 50_000
    assert connector.answer_callback_query.called


def test_default_admin_can_reject_pending_topup(env) -> None:
    AdminService.add_sub_admin(user_id=ADMIN, added_by=OWNER, permissions="", platform=PLATFORM)
    topup = _receipt()
    with (
        patch("apps.payments.topup._notify"),
        patch("apps.adminpanel.restrictions.record_action"),
    ):
        result, message = TopUpService.reject(
            topup_id=topup.pk, reviewer=ADMIN, reason="invalid receipt", platform=PLATFORM
        )

    topup.refresh_from_db()
    assert result is not None
    assert "رد شد" in message
    assert topup.status == TopUpStatus.REJECTED
    assert WalletService.balance_of(user_id=topup.user_id, platform=PLATFORM) == 0


def test_default_admin_can_approve_plan_payment(env) -> None:
    from apps.payments import card
    from apps.payments.models import PaymentRequestStatus
    from apps.subscriptions.models import Plan, Subscription

    AdminService.add_sub_admin(user_id=ADMIN, added_by=OWNER, permissions="", platform=PLATFORM)
    plan = Plan.objects.create(
        code="admin-review", title="Admin review", price=10_000, duration_days=30
    )
    request = card.create_request(user_id="771399", platform=PLATFORM, plan=plan, amount=10_000)
    with patch("apps.adminpanel.restrictions.record_action"):
        result, message = card.approve(request.pk, reviewer=ADMIN, platform=PLATFORM)

    request.refresh_from_db()
    assert result is not None
    assert "تایید شد" in message
    assert request.status == PaymentRequestStatus.APPROVED
    assert Subscription.objects.filter(user_id="771399", platform=PLATFORM).exists()


def test_default_admin_can_reject_plan_payment(env) -> None:
    from apps.payments import card
    from apps.payments.models import PaymentRequestStatus
    from apps.subscriptions.models import Plan

    AdminService.add_sub_admin(user_id=ADMIN, added_by=OWNER, permissions="", platform=PLATFORM)
    plan = Plan.objects.create(
        code="admin-reject", title="Admin reject", price=10_000, duration_days=30
    )
    request = card.create_request(user_id="771399", platform=PLATFORM, plan=plan, amount=10_000)
    with patch("apps.adminpanel.restrictions.record_action"):
        result, message = card.reject(
            request.pk, reviewer=ADMIN, reason="invalid receipt", platform=PLATFORM
        )

    request.refresh_from_db()
    assert result is not None
    assert "رد شد" in message
    assert request.status == PaymentRequestStatus.REJECTED


def test_topup_review_service_denies_non_admin_direct_calls(env) -> None:
    topup = _receipt()

    result, message = TopUpService.approve(topup_id=topup.pk, reviewer="771399", platform=PLATFORM)

    topup.refresh_from_db()
    assert result is None
    assert "دسترسی" in message
    assert topup.status == TopUpStatus.RECEIPT
    assert WalletService.balance_of(user_id=topup.user_id, platform=PLATFORM) == 0


def test_plan_payment_service_denies_non_admin_direct_calls(env) -> None:
    from apps.payments import card
    from apps.payments.models import PaymentRequestStatus
    from apps.subscriptions.models import Plan

    plan = Plan.objects.create(
        code="review-test", title="Review test", price=10_000, duration_days=30
    )
    request = card.create_request(user_id="771399", platform=PLATFORM, plan=plan, amount=10_000)

    result, message = card.approve(request.pk, reviewer="771399", platform=PLATFORM)

    request.refresh_from_db()
    assert result is None
    assert "دسترسی" in message
    assert request.status == PaymentRequestStatus.PENDING


def test_payment_reviews_do_not_return_or_modify_other_platform_requests(env) -> None:
    from apps.payments import card
    from apps.payments.models import PaymentRequestStatus
    from apps.subscriptions.models import Plan

    plan = Plan.objects.create(
        code="scope-test", title="Scope test", price=10_000, duration_days=30
    )
    request = card.create_request(user_id="771399", platform="bale", plan=plan, amount=10_000)
    topup = TopUp.objects.create(
        platform="bale",
        user_id="771399",
        amount=50_000,
        method="card",
        status=TopUpStatus.RECEIPT,
        receipt_image="topups/cross-platform.jpg",
    )

    card_result, _ = card.approve(request.pk, reviewer=OWNER, platform=PLATFORM)
    topup_result, _ = TopUpService.approve(topup_id=topup.pk, reviewer=OWNER, platform=PLATFORM)
    card_reject_result, _ = card.reject(request.pk, reviewer=OWNER, platform=PLATFORM)
    topup_reject_result, _ = TopUpService.reject(
        topup_id=topup.pk, reviewer=OWNER, platform=PLATFORM
    )

    request.refresh_from_db()
    topup.refresh_from_db()
    assert card_result is topup_result is card_reject_result is topup_reject_result is None
    assert request.status == PaymentRequestStatus.PENDING
    assert topup.status == TopUpStatus.RECEIPT


def test_duplicate_approval_cannot_credit_wallet_twice(env) -> None:
    AdminService.add_sub_admin(user_id=ADMIN, added_by=OWNER, permissions="", platform=PLATFORM)
    topup = _receipt()
    with (
        patch("apps.payments.topup._notify"),
        patch("apps.adminpanel.restrictions.record_action"),
    ):
        first = TopUpService.approve(topup_id=topup.pk, reviewer=ADMIN, platform=PLATFORM)
        second = TopUpService.approve(topup_id=topup.pk, reviewer=ADMIN, platform=PLATFORM)

    assert "اضافه شد" in first[1]
    assert "قبلاً" in second[1]
    assert WalletService.balance_of(user_id=topup.user_id, platform=PLATFORM) == 50_000
