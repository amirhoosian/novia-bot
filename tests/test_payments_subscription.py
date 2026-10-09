"""Tests for the payments app (Bale Wallet flow) and the subscriptions app."""

from unittest.mock import MagicMock

import pytest

from apps.payments.models import InvoiceStatus, Payment, PaymentLog
from apps.payments.services import (
    SANDBOX_PROVIDER_TOKEN,
    BalePaymentService,
    build_payload,
    parse_payload,
    provider_token,
)
from apps.subscriptions.models import Discount, Exemption, Plan, Subscription
from apps.subscriptions.services import SubscriptionError, SubscriptionService

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def bale_as_active_platform(monkeypatch):
    """These tests drive the Bale handler, so the active platform must be bale."""
    monkeypatch.setenv("ACTIVE_PLATFORM", "bale")


@pytest.fixture
def connector() -> MagicMock:
    """A fake Bale connector that records calls instead of hitting the network."""
    conn = MagicMock()
    conn.send_invoice.return_value = {"message_id": 1}
    conn.answer_pre_checkout_query.return_value = True
    conn.inquire_transaction.return_value = {"id": "tx1", "status": "paid"}
    return conn


class TestPayloads:
    """Invoice payloads must round-trip and stay short."""

    def test_build_and_parse(self) -> None:
        payload = build_payload("pro", "123")
        assert parse_payload(payload) == {
            "kind": "sub",
            "plan_code": "pro",
            "user_id": "123",
        }

    def test_payload_is_unique(self) -> None:
        assert build_payload("pro", "1") != build_payload("pro", "1")

    def test_payload_length(self) -> None:
        assert len(build_payload("a" * 50, "b" * 50)) <= 128

    def test_parse_garbage(self) -> None:
        assert parse_payload("nope") == {}

    def test_sandbox_token(self, monkeypatch) -> None:
        monkeypatch.delenv("BALE_PROVIDER_TOKEN", raising=False)
        monkeypatch.setenv("PAYMENT_SANDBOX", "true")
        assert provider_token() == SANDBOX_PROVIDER_TOKEN

    def test_real_token_wins(self, monkeypatch) -> None:
        monkeypatch.setenv("BALE_PROVIDER_TOKEN", "real-token")
        assert provider_token() == "real-token"


class TestPaymentFlow:
    """invoice → pre_checkout → successful_payment."""

    def test_create_invoice_defaults_to_sandbox(self, monkeypatch) -> None:
        monkeypatch.delenv("BALE_PROVIDER_TOKEN", raising=False)
        payment = BalePaymentService.create_invoice(
            user_id="1", plan_code="pro", title="حرفه‌ای", description="", amount=50000
        )
        assert payment.is_sandbox
        assert payment.status == InvoiceStatus.PENDING
        assert payment.payload.startswith("sub:pro:1:")

    def test_send_invoice_calls_api(self, connector) -> None:
        payment = BalePaymentService.create_invoice(
            user_id="1", plan_code="pro", title="حرفه‌ای", description="توضیح", amount=50000
        )
        result = BalePaymentService.sendInvoice(payment, chat_id="9", connector=connector)
        assert result == {"message_id": 1}
        assert connector.send_invoice.call_args.kwargs["prices"] == [
            {"label": "حرفه‌ای", "amount": 50000}
        ]
        assert PaymentLog.objects.filter(event="invoice_sent").count() == 1

    def test_pre_checkout_approves_valid_invoice(self, connector) -> None:
        payment = BalePaymentService.create_invoice(
            user_id="1", plan_code="pro", title="p", description="", amount=50000
        )
        ok = BalePaymentService.answerPreCheckoutQuery(
            pre_checkout_query_id="q1",
            invoice_payload=payment.payload,
            total_amount=50000,
            connector=connector,
        )
        assert ok is True
        assert connector.answer_pre_checkout_query.call_args.kwargs["ok"] is True

    def test_pre_checkout_rejects_amount_mismatch(self, connector) -> None:
        payment = BalePaymentService.create_invoice(
            user_id="1", plan_code="pro", title="p", description="", amount=50000
        )
        ok = BalePaymentService.answerPreCheckoutQuery(
            pre_checkout_query_id="q1",
            invoice_payload=payment.payload,
            total_amount=100,
            connector=connector,
        )
        assert ok is False
        kwargs = connector.answer_pre_checkout_query.call_args.kwargs
        assert kwargs["ok"] is False
        assert kwargs["error_message"]

    def test_pre_checkout_rejects_unknown_invoice(self, connector) -> None:
        ok = BalePaymentService.answerPreCheckoutQuery(
            pre_checkout_query_id="q1",
            invoice_payload="sub:ghost:1:aa",
            total_amount=100,
            connector=connector,
        )
        assert ok is False


class TestSubscriptions:
    """Plans, activation, discounts and exemptions."""

    def test_seed_default_plans(self) -> None:
        assert SubscriptionService.seed_default_plans() == 3
        assert SubscriptionService.seed_default_plans() == 0
        assert Plan.objects.count() == 3
        free = Plan.objects.get(code="free")
        assert (free.price, free.duration_days) == (0, 30)
        assert Plan.objects.get(code="pro").price == 50000
        assert Plan.objects.get(code="premium").price == 150000

    def test_create_custom_plan(self) -> None:
        plan = SubscriptionService.create_plan(
            code="semester", title="نیم‌سال", price=200000, duration_days=180
        )
        assert plan.duration_days == 180

    def test_create_plan_rejects_long_duration(self) -> None:
        with pytest.raises(SubscriptionError):
            SubscriptionService.create_plan(code="year", title="سال", price=1, duration_days=400)

    def test_create_plan_rejects_duplicate_code(self) -> None:
        SubscriptionService.create_plan(code="x", title="x", price=1, duration_days=30)
        with pytest.raises(SubscriptionError):
            SubscriptionService.create_plan(code="x", title="x", price=1, duration_days=30)

    def test_get_plan_by_code_and_id(self) -> None:
        plan = SubscriptionService.create_plan(code="p1", title="p1", price=100, duration_days=30)
        assert SubscriptionService.get_plan("p1") == plan
        assert SubscriptionService.get_plan(str(plan.pk)) == plan
        assert SubscriptionService.get_plan("missing") is None

    def test_activate_and_current(self) -> None:
        plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=50000)
        sub = SubscriptionService.activate(user_id="1", plan=plan)
        assert sub.is_valid
        assert SubscriptionService.current(user_id="1") == sub
        assert sub.remaining_days in (29, 30)

    def test_activate_extends(self) -> None:
        plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=50000)
        first = SubscriptionService.activate(user_id="1", plan=plan)
        first_expires = first.expires_at
        second = SubscriptionService.activate(user_id="1", plan=plan)
        assert second.expires_at > first_expires

    def test_activate_replaces_when_expired(self) -> None:
        from datetime import timedelta

        from django.utils import timezone

        plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=50000)
        sub = SubscriptionService.activate(user_id="1", plan=plan)
        Subscription.objects.filter(pk=sub.pk).update(expires_at=timezone.now() - timedelta(days=1))
        sub.refresh_from_db()
        assert sub.is_expired
        assert SubscriptionService.activate(user_id="1", plan=plan).expires_at > timezone.now()

    def test_cancel(self) -> None:
        plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=50000)
        SubscriptionService.activate(user_id="1", plan=plan)
        assert SubscriptionService.cancel(user_id="1") is True
        assert SubscriptionService.current(user_id="1") is None
        assert SubscriptionService.cancel(user_id="nobody") is False

    def test_toggle(self) -> None:
        plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=50000)
        SubscriptionService.activate(user_id="1", plan=plan)
        assert SubscriptionService.toggle(user_id="1") is False
        assert SubscriptionService.toggle(user_id="1") is True
        assert SubscriptionService.toggle(user_id="ghost") is None

    def test_discount_applies(self) -> None:
        plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=50000)
        Discount.objects.create(code="welcome10", title="خوش‌آمد", percent=10)
        quote = SubscriptionService.quote(user_id="1", plan=plan, discount_code="welcome10")
        assert quote.final_price == 45000
        assert quote.discount_code == "welcome10"

    def test_discount_never_negative(self) -> None:
        plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=1000)
        Discount.objects.create(code="huge", title="زیاد", percent=100)
        quote = SubscriptionService.quote(user_id="1", plan=plan, discount_code="huge")
        assert quote.final_price == 0

    def test_inactive_discount_ignored(self) -> None:
        plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=1000)
        Discount.objects.create(code="off", title="خاموش", percent=50, is_active=False)
        quote = SubscriptionService.quote(user_id="1", plan=plan, discount_code="off")
        assert quote.final_price == 1000

    def test_max_uses_exhausted(self) -> None:
        Discount.objects.create(code="one", title="یک‌بار", percent=50, max_uses=1, used_count=1)
        assert SubscriptionService.find_discount("one") is None

    def test_expired_discount_ignored(self) -> None:
        from datetime import timedelta

        from django.utils import timezone

        Discount.objects.create(
            code="old",
            title="قدیمی",
            percent=50,
            expires_at=timezone.now() - timedelta(days=1),
        )
        assert SubscriptionService.find_discount("old") is None

    def test_exemption_makes_it_free(self) -> None:
        plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=50000)
        Exemption.objects.create(user_id="1", reason="تست")
        quote = SubscriptionService.quote(user_id="1", plan=plan)
        assert quote.is_free
        assert quote.is_exempt

    def test_exemption_for_specific_plan(self) -> None:
        Exemption.objects.create(user_id="1", plan_code="premium")
        assert SubscriptionService.is_exempt(user_id="1", plan_code="premium")
        assert not SubscriptionService.is_exempt(user_id="1", plan_code="pro")

    def test_activate_from_payment(self) -> None:
        Plan.objects.create(code="pro", title="حرفه‌ای", price=50000)
        payment = BalePaymentService.create_invoice(
            user_id="42", plan_code="pro", title="حرفه‌ای", description="", amount=50000
        )
        sub = SubscriptionService.activate_from_payment(payment)
        assert sub.user_id == "42"
        assert sub.source == "payment"

    def test_activate_from_unknown_plan(self) -> None:
        payment = BalePaymentService.create_invoice(
            user_id="42", plan_code="ghost", title="x", description="", amount=1
        )
        with pytest.raises(SubscriptionError):
            SubscriptionService.activate_from_payment(payment)

    def test_grant_free(self) -> None:
        Plan.objects.create(code="free", title="رایگان", price=0, is_default=True)
        assert SubscriptionService.grant_free(user_id="5").is_valid

    def test_stats(self) -> None:
        plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=50000)
        SubscriptionService.activate(user_id="1", plan=plan)
        stats = SubscriptionService.stats()
        assert stats["total"] == 1
        assert stats["active"] == 1

    def test_grant_free_honors_a_custom_duration(self) -> None:
        """The panel offers 7/30/90 days; the plan length must not win."""
        from datetime import timedelta

        from django.utils import timezone

        plan = Plan.objects.create(
            code="free", title="رایگان", price=0, is_default=True, duration_days=30
        )
        assert plan.duration_days == 30

        sub = SubscriptionService.grant_free(user_id="5", days=7)

        assert sub.expires_at is not None
        assert sub.expires_at <= timezone.now() + timedelta(days=7, minutes=1)
        assert sub.expires_at > timezone.now() + timedelta(days=6)

        # With no override the plan's own duration still applies.
        default_days = SubscriptionService.grant_free(user_id="6")
        assert default_days.expires_at is not None
        assert default_days.expires_at <= timezone.now() + timedelta(days=30, minutes=1)

    def test_perpetual_subscription_counts_as_active(self) -> None:
        """A row with no expiry never expires — it must not be undercounted."""
        plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=50000, duration_days=30)
        SubscriptionService.activate(user_id="1", plan=plan)  # expires in 30 days
        Subscription.objects.create(user_id="2", plan=plan, is_active=True, expires_at=None)

        stats = SubscriptionService.stats()
        assert stats["total"] == 2
        assert stats["active"] == 2  # both are valid: is_valid() says so

    def test_subscription_str(self) -> None:
        plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=50000)
        sub = SubscriptionService.activate(user_id="1", plan=plan)
        assert "1" in str(sub)


class TestSubscriptionCommands:
    """/plans, /subscribe, /my_subscription, /cancel_subscription."""

    @staticmethod
    def _handler() -> tuple[object, list[str]]:
        from apps.bridge.commands import BaleCommandHandler

        handler = BaleCommandHandler.__new__(BaleCommandHandler)
        sent: list[str] = []
        handler.send_message = lambda chat_id, text: sent.append(text)  # type: ignore[method-assign]
        return handler, sent

    def test_plans_lists_seeded_plans(self) -> None:
        """The MENU_V2 dashboard lists the seeded tiers with the free one marked."""
        SubscriptionService.seed_default_plans()
        handler, sent = self._handler()
        handler.handle_plans("1", "2")
        assert "خرید اشتراک" in sent[0]
        assert "رایگان" in sent[0]

    def test_plans_when_empty(self) -> None:
        handler, sent = self._handler()
        handler.handle_plans("1", "2")
        assert "🚧" in sent[0]

    def test_subscribe_without_token_is_graceful(self, monkeypatch) -> None:
        monkeypatch.setenv("PAYMENT_MODE", "bale")
        monkeypatch.delenv("BALE_PROVIDER_TOKEN", raising=False)
        handler, sent = self._handler()
        handler.handle_command("1", "2", "/subscribe pro")
        assert "در حال راه‌اندازی" in sent[0]

    def test_subscribe_free_plan_activates(self, monkeypatch) -> None:
        monkeypatch.setenv("BALE_PROVIDER_TOKEN", "tok")
        SubscriptionService.seed_default_plans()
        handler, sent = self._handler()
        handler.handle_command("1", "55", "/subscribe free")
        assert "فعال شد" in sent[0]
        assert SubscriptionService.current(user_id="55") is not None

    def test_subscribe_unknown_plan(self, monkeypatch) -> None:
        monkeypatch.setenv("BALE_PROVIDER_TOKEN", "tok")
        SubscriptionService.seed_default_plans()
        handler, sent = self._handler()
        handler.handle_command("1", "55", "/subscribe nope")
        assert "چنین پلنی پیدا نشد" in sent[0]

    def test_subscribe_paid_plan_creates_invoice(self, monkeypatch) -> None:
        monkeypatch.setenv("PAYMENT_MODE", "bale")
        monkeypatch.setenv("BALE_PROVIDER_TOKEN", "tok")
        Plan.objects.create(code="pro", title="حرفه‌ای", price=50000)
        handler, sent = self._handler()
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                "apps.payments.services.BalePaymentService.sendInvoice",
                staticmethod(lambda payment, chat_id: {"message_id": 1}),
            )
            handler.handle_command("1", "56", "/subscribe pro")
        assert Payment.objects.filter(user_id="56").count() == 1
        assert any("صورتحساب" in m for m in sent)

    def test_subscribe_without_arguments_lists_plans(self, monkeypatch) -> None:
        monkeypatch.setenv("BALE_PROVIDER_TOKEN", "tok")
        SubscriptionService.seed_default_plans()
        handler, sent = self._handler()
        handler.handle_command("1", "57", "/subscribe")
        assert len(sent) >= 2
        assert any("subscribe" in m for m in sent)

    def test_my_subscription_none(self) -> None:
        handler, sent = self._handler()
        handler.handle_my_subscription("1", "88")
        assert "هنوز اشتراک فعالی ندارید" in sent[0]

    def test_my_subscription_active(self) -> None:
        plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=50000)
        SubscriptionService.activate(user_id="89", plan=plan)
        handler, sent = self._handler()
        handler.handle_my_subscription("1", "89")
        assert "اشتراک شما" in sent[0]
        assert "حرفه‌ای" in sent[0]

    def test_my_subscription_cancelled(self) -> None:
        plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=50000)
        SubscriptionService.activate(user_id="90", plan=plan)
        SubscriptionService.cancel(user_id="90")
        handler, sent = self._handler()
        handler.handle_my_subscription("1", "90")
        assert "غیرفعال" in sent[0]

    def test_cancel_subscription(self) -> None:
        plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=50000)
        SubscriptionService.activate(user_id="91", plan=plan)
        handler, sent = self._handler()
        handler.handle_command("1", "91", "/cancel_subscription")
        assert "لغو شد" in sent[0]

    def test_cancel_without_subscription(self) -> None:
        handler, sent = self._handler()
        handler.handle_command("1", "92", "/cancel_subscription")
        assert "پیدا نشد" in sent[0]
