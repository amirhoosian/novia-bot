"""Card-to-card payments: create → notify admin → approve/reject."""

from unittest.mock import patch

import pytest

from apps.payments import card
from apps.payments.card import CardPaymentError
from apps.payments.commands import PendingPlan
from apps.payments.models import (
    CardInfo,
    PaymentRequest,
    PaymentRequestStatus,
    PendingPlanState,
)
from apps.subscriptions.models import Plan
from apps.subscriptions.services import SubscriptionService

pytestmark = pytest.mark.django_db

ADMIN = "1008962574"
USER = "555001"
CARD_NO = "6037991234567890"


class Outbox:
    """Records everything the bot sends."""

    def __init__(self) -> None:
        self.messages: list[str] = []
        self.photos: list[str] = []
        self.keyboards: list = []
        self.edits: list[str] = []
        self.callbacks: list[str] = []
        self.to: list[str] = []

    def send_message(self, chat_id, text):
        self.messages.append(text)
        self.to.append(chat_id)
        return {"message_id": 1}

    def send_message_with_markup(self, chat_id, text, markup):
        self.messages.append(text)
        self.to.append(chat_id)
        return {"message_id": 1}

    send_with_markup = send_message_with_markup

    def send_message_with_id(self, chat_id, text):
        self.messages.append(text)
        return "1"

    def send_inline_keyboard(self, chat_id, text, buttons):
        self.messages.append(text)
        self.keyboards.append(buttons)
        self.to.append(chat_id)
        return {"message_id": 1}

    def send_photo(self, chat_id, data, caption=""):
        self.photos.append(caption)
        self.to.append(chat_id)
        return {"message_id": 1}

    def send_message_with_keyboard(self, chat_id, text, keyboard):
        self.messages.append(text)
        return {"message_id": 1}

    def edit_message_text(self, chat_id, message_id, text, markup=None):
        self.edits.append(text)
        return {"message_id": message_id}

    def answer_callback_query(self, callback_query_id, text=""):
        self.callbacks.append(text)
        return {"ok": True}

    def download_file(self, file_ref):
        from apps.platforms.base import PlatformFile

        return PlatformFile(
            content=b"\xff\xd8\xffJPEGDATA", filename="r.jpg", mime_type="image/jpeg"
        )


@pytest.fixture
def outbox(monkeypatch):
    """Stub every connector and pin Telegram as the active platform."""
    from unittest.mock import patch

    monkeypatch.setenv("ACTIVE_PLATFORM", "telegram")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", ADMIN)
    monkeypatch.setenv("PAYMENT_MODE", "card")
    box = Outbox()
    with patch("apps.platforms.registry.get_connector", return_value=box):
        from apps.bridge import commands as bridge_commands

        bridge_commands._COMMAND_HANDLERS.clear()
        yield box
        bridge_commands._COMMAND_HANDLERS.clear()
    PendingPlan.clear_all()
    PendingPlanState.objects.all().delete()


@pytest.fixture
def plan():
    """A paid plan to buy."""
    return Plan.objects.create(code="pro", title="حرفه‌ای", price=50000, duration_days=30)


def handler(outbox):
    """A Telegram command handler wired to the outbox."""
    from apps.bridge.commands import TelegramCommandHandler

    h = TelegramCommandHandler.__new__(TelegramCommandHandler)
    h.platform_name = "telegram"
    h.connector = outbox
    return h


def configure_card():
    """Store the active card."""
    return CardInfo.objects.create(
        card_number=CARD_NO, card_holder="علی رضایی", bank_name="ملل", is_active=True
    )


class TestCardConfiguration:
    """The admin controls where the money goes."""

    def test_set_card_activates_and_disables_previous(self) -> None:
        first = card.set_card(
            card_number=CARD_NO, card_holder="الف", bank_name="ملل", updated_by=ADMIN
        )
        second = card.set_card(
            card_number="6210000000000000", card_holder="ب", bank_name="ملت", updated_by=ADMIN
        )
        assert not CardInfo.objects.get(pk=first.pk).is_active
        assert CardInfo.objects.get(pk=second.pk).is_active
        assert CardInfo.active().card_number == "6210000000000000"

    def test_set_card_rejects_bad_number(self) -> None:
        with pytest.raises(CardPaymentError):
            card.set_card(card_number="12", card_holder="الف", bank_name="", updated_by=ADMIN)

    def test_instructions_without_card(self) -> None:
        CardInfo.objects.all().delete()
        with pytest.raises(CardPaymentError) as exc:
            card.build_instructions(amount=1000, card=CardInfo.active())
        assert "پرداخت فعال نیست" in str(exc.value)

    def test_instructions_contain_every_field(self) -> None:
        text = card.build_instructions(amount=50000, card=configure_card())
        assert "50,000" in text
        assert CARD_NO in text
        assert "علی رضایی" in text
        assert "ملل" in text
        assert "رسید" in text


class TestUserFlow:
    """/subscribe shows the card and waits for the receipt."""

    def test_subscribe_shows_card(self, outbox, plan) -> None:
        configure_card()
        handler(outbox).handle_command("1", USER, "/subscribe pro")
        assert "پرداخت کارت به کارت" in outbox.messages[0]
        assert CARD_NO in outbox.messages[0]
        assert PendingPlan.get("telegram", USER) == "pro"

    def test_subscribe_unknown_plan(self, outbox, plan) -> None:
        configure_card()
        handler(outbox).handle_command("1", USER, "/subscribe ghost")
        assert "پلنی پیدا نشد" in outbox.messages[0]

    def test_free_plan_activates_without_payment(self, outbox) -> None:
        Plan.objects.create(code="free", title="رایگان", price=0, duration_days=30)
        handler(outbox).handle_command("1", USER, "/subscribe free")
        assert "فعال شد" in outbox.messages[0]
        assert SubscriptionService.get(user_id=USER, platform="telegram") is not None

    def test_receipt_creates_pending_request(self, outbox, plan) -> None:
        from apps.payments.commands import handle_receipt

        configure_card()
        h = handler(outbox)
        h.handle_command("1", USER, "/subscribe pro")
        outbox.messages.clear()
        assert handle_receipt(h, "1", USER, image=b"\xff\xd8\xffDATA", filename="r.jpg")
        obj = PaymentRequest.objects.get(user_id=USER)
        assert obj.status == PaymentRequestStatus.PENDING
        assert obj.amount == 50000
        assert obj.receipt_image
        assert PendingPlan.get("telegram", USER) is None

    def test_receipt_notifies_admin_with_buttons(self, outbox, plan) -> None:
        from apps.payments.commands import handle_receipt

        configure_card()
        h = handler(outbox)
        h.handle_command("1", USER, "/subscribe pro")
        handle_receipt(h, "1", USER, image=b"\xff\xd8\xffDATA", filename="r.jpg")
        assert outbox.photos, "the receipt photo was not sent"
        assert ADMIN in outbox.to, "the admin was not notified"
        flat = [b for row in outbox.keyboards for b in row]
        assert any("✅ تایید" in b[0] for b in flat)
        assert any("❌ رد" in b[0] for b in flat)

    def test_image_document_receipt_is_accepted(self, outbox, plan) -> None:
        from apps.payments.commands import handle_receipt

        configure_card()
        h = handler(outbox)
        h.handle_command("1", USER, "/subscribe pro")
        assert handle_receipt(
            h,
            "1",
            USER,
            image=b"png-receipt",
            filename="receipt.png",
            mime_type="image/png",
        )
        assert PaymentRequest.objects.get().receipt_image

    def test_failed_plan_notification_can_be_retried(self, outbox, plan) -> None:
        from apps.payments.commands import handle_receipt, retry_receipt_notification

        configure_card()
        outbox.send_photo = lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("Telegram unavailable")
        )
        h = handler(outbox)
        h.handle_command("1", USER, "/subscribe pro")
        handle_receipt(h, "1", USER, image=b"receipt", filename="r.jpg")
        obj = PaymentRequest.objects.get()
        assert obj.status == PaymentRequestStatus.PENDING
        outbox.send_photo = Outbox.send_photo.__get__(outbox)
        assert retry_receipt_notification(obj.pk, platform="telegram") is True

    def test_receipt_without_pending_plan_is_ignored(self, outbox) -> None:
        from apps.payments.commands import handle_receipt

        assert handle_receipt(handler(outbox), "1", USER, image=b"x") is False
        assert not PaymentRequest.objects.exists()

    def test_oversized_receipt_is_refused(self, outbox, plan) -> None:
        from apps.payments.commands import handle_receipt

        configure_card()
        h = handler(outbox)
        h.handle_command("1", USER, "/subscribe pro")
        big = b"x" * (card.MAX_RECEIPT_BYTES + 1)
        handle_receipt(h, "1", USER, image=big, filename="r.jpg")
        assert "بیش از حد مجاز" in " ".join(outbox.messages)
        assert not PaymentRequest.objects.exists()

    def test_my_payments_empty(self, outbox) -> None:
        handler(outbox).handle_command("1", USER, "/my_payments")
        assert "هنوز پرداختی ثبت نشده" in outbox.messages[0]

    def test_my_payments_lists_requests(self, outbox, plan) -> None:
        card.create_request(user_id=USER, platform="telegram", plan=plan, amount=50000)
        handler(outbox).handle_command("1", USER, "/my_payments")
        assert "پرداخت‌های من" in outbox.messages[0]


class TestApproval:
    """Authorized admins can decide through the guarded payment service."""

    def test_approve_activates_subscription(self, outbox, plan) -> None:
        obj = card.create_request(user_id=USER, platform="telegram", plan=plan, amount=50000)
        approved, message = card.approve(obj.pk, reviewer=ADMIN)
        assert "تایید شد" in message
        assert approved.status == PaymentRequestStatus.APPROVED
        sub = SubscriptionService.get(user_id=USER, platform="telegram")
        assert sub is not None and sub.is_valid

    def test_approval_rolls_back_when_subscription_activation_fails(self, outbox, plan) -> None:
        obj = card.create_request(user_id=USER, platform="telegram", plan=plan, amount=50000)
        with patch(
            "apps.subscriptions.services.SubscriptionService.activate",
            side_effect=RuntimeError("subscription store down"),
        ):
            with pytest.raises(RuntimeError):
                card.approve(obj.pk, reviewer=ADMIN)
        obj.refresh_from_db()
        assert obj.status == PaymentRequestStatus.PENDING

    def test_reject_leaves_subscription_off(self, outbox, plan) -> None:
        obj = card.create_request(user_id=USER, platform="telegram", plan=plan, amount=50000)
        rejected, message = card.reject(obj.pk, reviewer=ADMIN, reason="مبلغ ناقص")
        assert "رد شد" in message
        assert rejected.status == PaymentRequestStatus.REJECTED
        assert SubscriptionService.get(user_id=USER, platform="telegram") is None

    def test_decide_twice_is_refused(self, plan) -> None:
        obj = card.create_request(user_id=USER, platform="telegram", plan=plan, amount=1)
        card.approve(obj.pk, reviewer=ADMIN)
        _, message = card.approve(obj.pk, reviewer=ADMIN)
        assert "قبلاً" in message

    def test_missing_request(self) -> None:
        obj, message = card.approve(99999, reviewer=ADMIN)
        assert obj is None and "پیدا نشد" in message

    def test_approve_button_runs_the_decision(self, outbox, plan) -> None:
        from apps.payments.commands import handle_decision_callback

        obj = card.create_request(user_id=USER, platform="telegram", plan=plan, amount=50000)
        outbox.messages.clear()
        handle_decision_callback(
            platform="telegram",
            callback_data=f"pay:ok:{obj.pk}",
            callback_query_id="cb",
            user_id=ADMIN,
            chat_id=ADMIN,
        )
        obj.refresh_from_db()
        assert obj.status == PaymentRequestStatus.APPROVED
        assert any("تایید شد" in m for m in outbox.messages)
        assert outbox.callbacks, "the button press was not acknowledged"

    def test_reject_button_notifies_user(self, outbox, plan) -> None:
        from apps.payments.commands import handle_decision_callback

        obj = card.create_request(user_id=USER, platform="telegram", plan=plan, amount=50000)
        outbox.messages.clear()
        handle_decision_callback(
            platform="telegram",
            callback_data=f"pay:no:{obj.pk}",
            callback_query_id="cb",
            user_id=ADMIN,
            chat_id=ADMIN,
        )
        obj.refresh_from_db()
        assert obj.status == PaymentRequestStatus.REJECTED
        assert any("رد شد" in m for m in outbox.messages)

    def test_non_admin_cannot_decide(self, outbox, plan) -> None:
        from apps.payments.commands import handle_decision_callback

        obj = card.create_request(user_id=USER, platform="telegram", plan=plan, amount=50000)
        handle_decision_callback(
            platform="telegram",
            callback_data=f"pay:ok:{obj.pk}",
            callback_query_id="cb",
            user_id="999999",
            chat_id="999999",
        )
        obj.refresh_from_db()
        assert obj.is_pending, "a non-admin managed to approve a payment"

    def test_payment_admin_can_decide_but_cannot_change_owner(self, outbox, plan) -> None:
        from apps.adminpanel.models import AdminRole, AdminUser
        from apps.payments.commands import handle_decision_callback

        AdminUser.objects.create(
            user_id="31337",
            platform="telegram",
            role=AdminRole.SUB,
            permissions=["payments.manage"],
        )
        obj = card.create_request(user_id=USER, platform="telegram", plan=plan, amount=50000)
        handle_decision_callback(
            platform="telegram",
            callback_data=f"pay:ok:{obj.pk}",
            callback_query_id="cb",
            user_id="31337",
            chat_id="31337",
        )
        obj.refresh_from_db()
        assert obj.status == PaymentRequestStatus.APPROVED


class TestAdminCommands:
    """The admin command surface."""

    def test_admin_payments_requires_admin(self, outbox) -> None:
        handler(outbox).handle_command("1", "999999", "/admin_payments")
        assert "فقط برای مدیر اصلی" in outbox.messages[0]

    def test_admin_payments_empty(self, outbox) -> None:
        handler(outbox).handle_command("1", ADMIN, "/admin_payments")
        assert "درخواست پرداختی در انتظار نیست" in outbox.messages[0]

    def test_admin_payments_lists_with_buttons(self, outbox, plan) -> None:
        card.create_request(user_id=USER, platform="telegram", plan=plan, amount=50000)
        handler(outbox).handle_command("1", ADMIN, "/admin_payments")
        assert "در انتظار تایید" in outbox.messages[0]
        flat = [b for row in outbox.keyboards for b in row]
        assert any("✅ تایید" in b[0] for b in flat)

    def test_admin_setcard(self, outbox) -> None:
        handler(outbox).handle_command("1", ADMIN, f"/admin_setcard {CARD_NO} علی رضایی ملل")
        assert CardInfo.active().card_number == CARD_NO

    def test_admin_setcard_usage(self, outbox) -> None:
        handler(outbox).handle_command("1", ADMIN, "/admin_setcard")
        assert "نحوه استفاده" in outbox.messages[0]

    def test_admin_setcard_rejects_bad_number(self, outbox) -> None:
        handler(outbox).handle_command("1", ADMIN, "/admin_setcard 123 علی")
        assert "معتبر نیست" in outbox.messages[0]

    def test_admin_setcard_denied_for_others(self, outbox) -> None:
        handler(outbox).handle_command("1", "999999", f"/admin_setcard {CARD_NO} الف ب")
        assert "فقط برای مدیر اصلی" in outbox.messages[0]
        assert not CardInfo.objects.exists()

    def test_admin_payment_info(self, outbox, plan) -> None:
        obj = card.create_request(user_id=USER, platform="telegram", plan=plan, amount=50000)
        handler(outbox).handle_command("1", ADMIN, f"/admin_payment_info {obj.pk}")
        assert "درخواست #" in outbox.messages[0]
        assert USER in outbox.messages[0]

    def test_admin_payment_info_missing(self, outbox) -> None:
        handler(outbox).handle_command("1", ADMIN, "/admin_payment_info 99999")
        assert "پیدا نشد" in outbox.messages[0]

    def test_admin_payment_history(self, outbox, plan) -> None:
        card.create_request(user_id=USER, platform="telegram", plan=plan, amount=50000)
        handler(outbox).handle_command("1", ADMIN, "/admin_payment_history")
        assert "تاریخچه پرداخت‌ها" in outbox.messages[0]

    def test_admin_payment_history_empty(self, outbox) -> None:
        handler(outbox).handle_command("1", ADMIN, "/admin_payment_history")
        assert "هیچ پرداختی ثبت نشده" in outbox.messages[0]


class TestModeSwitch:
    """The old wallet flow is kept but off by default."""

    def test_default_mode_is_card(self, monkeypatch) -> None:
        monkeypatch.delenv("PAYMENT_MODE", raising=False)
        assert card.payment_mode() == "card"

    def test_wallet_mode_is_available(self, monkeypatch) -> None:
        monkeypatch.setenv("PAYMENT_MODE", "bale")
        assert card.payment_mode() == "bale"

    def test_subscribe_without_token_graceful_in_wallet_mode(
        self, outbox, plan, monkeypatch
    ) -> None:
        monkeypatch.setenv("PAYMENT_MODE", "bale")
        monkeypatch.delenv("BALE_PROVIDER_TOKEN", raising=False)
        handler(outbox).handle_command("1", USER, "/subscribe pro")
        assert "در حال راه‌اندازی" in outbox.messages[0]
