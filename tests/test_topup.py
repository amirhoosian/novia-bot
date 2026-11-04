"""Wallet top-up: gateways, service, Mini App endpoints and permissions.

Three boundaries are under test here:

* **money** — the wallet is credited exactly once, no matter how many times
  a gateway redirect or an admin press arrives;
* **trust** — the browser never decides anything: verification goes through
  the gateway's own ``verify`` call, and card receipts need an admin;
* **permissions** — a user (or a sub-admin without ``payments.manage``) may not approve
  their own top-up.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.utils import OperationalError
from django.test import Client

from apps.payments import gateways
from apps.payments.models import CardInfo, TopUp, TopUpMethod, TopUpStatus
from apps.payments.topup import (
    MAX_TOPUP_AMOUNT,
    MIN_TOPUP_AMOUNT,
    PendingTopUp,
    TopUpError,
    TopUpService,
    decision_buttons,
)
from apps.wallet.services import WalletService
from tests.payment_fixtures import receipt_image as _receipt_image
from tests.test_webapp_and_userinfo import make_init_data

pytestmark = pytest.mark.django_db

TOKEN = "123456:TEST-TOKEN"
ADMIN = "1008962574"
CALLBACK = "/api/v1/payments/topup/callback/"


@pytest.fixture
def env(monkeypatch):
    """Telegram active, a known admin id and a deterministic bot token."""
    monkeypatch.setenv("ACTIVE_PLATFORM", "telegram")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", ADMIN)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    return monkeypatch


@pytest.fixture
def card(env):
    """An active card to pay into (the card-to-card fallback)."""
    return CardInfo.objects.create(
        card_number="6037000000000000",
        card_holder="نویدیا",
        bank_name="ملی",
        is_active=True,
    )


@pytest.fixture
def zarinpal(env):
    """ZarinPal selected with a merchant id (still sandboxed)."""
    monkeypatch = env
    monkeypatch.setenv("PAYMENT_GATEWAY", "zarinpal")
    monkeypatch.setenv("ZARINPAL_MERCHANT_ID", "M-123")
    monkeypatch.setenv("PAYMENT_SANDBOX", "true")
    return monkeypatch


@pytest.fixture
def notify():
    """Never touch the real Telegram API from a top-up notice."""
    with patch("apps.platforms.registry.get_connector") as connector:
        yield connector


def balance(user_id: str = "4242") -> int:
    """Return a user's wallet balance (0 when they have no wallet yet)."""
    return WalletService.balance_of(user_id=user_id, platform="telegram")


# --- configuration ---------------------------------------------------------


class TestConfig:
    """What the Mini App is told about the top-up screen."""

    def test_card_only_install(self, env) -> None:
        cfg = TopUpService.config()
        assert cfg["gateway"] == ""
        assert cfg["card"] is None
        assert cfg["min_amount"] == MIN_TOPUP_AMOUNT
        assert cfg["max_amount"] == MAX_TOPUP_AMOUNT
        assert cfg["sales_open"] is True

    def test_card_is_reported_when_configured(self, env, card) -> None:
        cfg = TopUpService.config()
        assert cfg["card"]["number"] == card.card_number

    def test_gateway_is_reported_when_configured(self, zarinpal) -> None:
        cfg = TopUpService.config()
        assert cfg["gateway"] == "zarinpal"
        assert cfg["gateway_label"] == "زرین‌پال"


# --- gateway selection -----------------------------------------------------


class TestGatewaySelection:
    """``PAYMENT_GATEWAY`` only selects a gateway when its key exists."""

    def test_unset_means_card_only(self, env) -> None:
        assert gateways.configured_gateway_name() == ""
        assert gateways.get_gateway() is None

    def test_unknown_gateway_is_ignored(self, env, monkeypatch) -> None:
        monkeypatch.setenv("PAYMENT_GATEWAY", "paypal")
        assert gateways.configured_gateway_name() == ""

    def test_missing_merchant_id_disables_zarinpal(self, env, monkeypatch) -> None:
        monkeypatch.setenv("PAYMENT_GATEWAY", "zarinpal")
        assert gateways.configured_gateway_name() == ""

    def test_missing_key_disables_idpay(self, env, monkeypatch) -> None:
        monkeypatch.setenv("PAYMENT_GATEWAY", "idpay")
        assert gateways.configured_gateway_name() == ""

    def test_configured_gateways_resolve(self, zarinpal) -> None:
        assert isinstance(gateways.get_gateway(), gateways.ZarinPalGateway)

    def test_idpay_needs_its_key(self, env, monkeypatch) -> None:
        monkeypatch.setenv("PAYMENT_GATEWAY", "idpay")
        monkeypatch.setenv("IDPAY_API_KEY", "K-1")
        assert isinstance(gateways.get_gateway(), gateways.IDPayGateway)

    def test_sandbox_header_is_sent(self, env, monkeypatch) -> None:
        monkeypatch.setenv("IDPAY_API_KEY", "K-1")
        monkeypatch.setenv("PAYMENT_SANDBOX", "true")
        headers = gateways.IDPayGateway()._headers
        assert headers["X-SANDBOX"] == "1"
        monkeypatch.setenv("PAYMENT_SANDBOX", "false")
        assert "X-SANDBOX" not in gateways.IDPayGateway()._headers


# --- gateway protocol ------------------------------------------------------


class TestZarinPal:
    """ZarinPal request/verify, with the HTTP layer stubbed out."""

    def test_request_returns_authority_and_url(self, zarinpal) -> None:
        payload = {"data": {"authority": "A100", "start_url": "https://x/StartPay/A100"}}
        with patch.object(gateways, "_post_json", return_value=payload) as post:
            authority, url = gateways.ZarinPalGateway().request_payment(
                amount=50_000, callback_url="https://cb/", description="d", order_id="1"
            )
        assert authority == "A100"
        assert url.endswith("A100")
        body = post.call_args.kwargs["payload"]
        assert body["amount"] == 50_000
        assert body["merchant_id"] == "M-123"
        assert body["callback_url"] == "https://cb/"

    def test_request_without_merchant_id_refuses(self, env) -> None:
        with pytest.raises(gateways.GatewayError):
            gateways.ZarinPalGateway().request_payment(
                amount=50_000, callback_url="https://cb/", description="d", order_id="1"
            )

    def test_request_surfaces_a_gateway_error(self, zarinpal) -> None:
        with patch.object(
            gateways, "_post_json", return_value={"errors": {"code": -11, "message": "مبلغ"}}
        ):
            with pytest.raises(gateways.GatewayError) as err:
                gateways.ZarinPalGateway().request_payment(
                    amount=50_000, callback_url="https://cb/", description="d", order_id="1"
                )
        assert "مبلغ" in str(err.value)

    @pytest.mark.parametrize("code", [100, 101])
    def test_verify_accepts_paid_codes(self, zarinpal, code: int) -> None:
        payload = {"data": {"code": code, "ref_id": "REF1", "message": "ok"}}
        with patch.object(gateways, "_post_json", return_value=payload):
            paid, ref, _ = gateways.ZarinPalGateway().verify(amount=50_000, authority="A100")
        assert paid is True
        assert ref == "REF1"

    def test_verify_rejects_unpaid(self, zarinpal) -> None:
        payload = {"errors": {"code": -51, "message": "پرداخت انجام نشده"}}
        with patch.object(gateways, "_post_json", return_value=payload):
            paid, ref, message = gateways.ZarinPalGateway().verify(amount=50_000, authority="A100")
        assert paid is False
        assert ref == ""
        assert "انجام نشده" in message


class TestIDPay:
    """IDPay request/verify, with the HTTP layer stubbed out."""

    @pytest.fixture
    def idpay(self, env, monkeypatch):
        monkeypatch.setenv("PAYMENT_GATEWAY", "idpay")
        monkeypatch.setenv("IDPAY_API_KEY", "K-1")
        return monkeypatch

    def test_request_returns_id_and_link(self, idpay) -> None:
        payload = {"id": "P-9", "link": "https://idpay.ir/p/P-9"}
        with patch.object(gateways, "_post_json", return_value=payload) as post:
            payment_id, url = gateways.IDPayGateway().request_payment(
                amount=70_000, callback_url="https://cb/", description="d", order_id="7"
            )
        assert (payment_id, url) == ("P-9", "https://idpay.ir/p/P-9")
        assert post.call_args.kwargs["payload"]["order_id"] == "7"
        assert post.call_args.kwargs["headers"]["X-API-KEY"] == "K-1"

    def test_request_without_key_refuses(self, env) -> None:
        with pytest.raises(gateways.GatewayError):
            gateways.IDPayGateway().request_payment(
                amount=1, callback_url="https://cb/", description="d", order_id="1"
            )

    def test_verify_accepts_100(self, idpay) -> None:
        with patch.object(gateways, "_post_json", return_value={"status": 100, "track_id": 55}):
            paid, ref, _ = gateways.IDPayGateway().verify(amount=1, authority="P-9", order_id="7")
        assert (paid, ref) == (True, "55")

    def test_verify_rejects_cancel(self, idpay) -> None:
        with patch.object(
            gateways, "_post_json", return_value={"status": -7, "error_message": "لغو شده"}
        ):
            paid, _, message = gateways.IDPayGateway().verify(
                amount=1, authority="P-9", order_id="7"
            )
        assert paid is False
        assert "لغو شده" in message


# --- creation --------------------------------------------------------------


class TestCreate:
    """Amount limits, the sales window and the method choice."""

    def test_amount_too_small_is_refused(self, env, card) -> None:
        with pytest.raises(TopUpError):
            TopUpService.create(user_id="4242", amount=MIN_TOPUP_AMOUNT - 1, platform="telegram")

    def test_amount_too_large_is_refused(self, env, card) -> None:
        with pytest.raises(TopUpError):
            TopUpService.create(user_id="4242", amount=MAX_TOPUP_AMOUNT + 1, platform="telegram")

    def test_non_numeric_amount_is_refused(self, env, card) -> None:
        with pytest.raises(TopUpError):
            TopUpService.create(user_id="4242", amount="free", platform="telegram")  # type: ignore[arg-type]

    def test_sales_window_pauses_topups(self, env, card) -> None:
        from apps.core import bot_settings

        bot_settings.set_sales(open_=False, updated_by=ADMIN)
        try:
            with pytest.raises(TopUpError) as err:
                TopUpService.create(user_id="4242", amount=50_000, platform="telegram")
        finally:
            bot_settings.set_sales(open_=True, updated_by=ADMIN)
        assert "متوقف" in str(err.value)

    def test_card_without_a_configured_card_fails(self, env) -> None:
        with pytest.raises(TopUpError):
            TopUpService.create(user_id="4242", amount=50_000, platform="telegram", method="card")

    def test_card_request_is_created_pending(self, env, card) -> None:
        topup = TopUpService.create(
            user_id="4242", amount=50_000, platform="telegram", method="card"
        )
        assert topup.status == TopUpStatus.PENDING
        assert topup.method == TopUpMethod.CARD
        assert topup.authority == ""
        assert topup.start_url == ""

    def test_auto_falls_back_to_card_without_a_gateway(self, env, card) -> None:
        topup = TopUpService.create(user_id="4242", amount=50_000, platform="telegram")
        assert topup.method == TopUpMethod.CARD

    def test_explicit_gateway_without_one_fails(self, env, card) -> None:
        with pytest.raises(TopUpError):
            TopUpService.create(
                user_id="4242", amount=50_000, platform="telegram", method="gateway"
            )

    def test_auto_uses_the_gateway_when_configured(self, zarinpal) -> None:
        payload = {"data": {"authority": "A777", "start_url": "https://x/StartPay/A777"}}
        with patch.object(gateways, "_post_json", return_value=payload):
            topup = TopUpService.create(
                user_id="4242",
                amount=90_000,
                platform="telegram",
                method="auto",
                callback_url="https://host/api/v1/payments/topup/callback/",
            )
        assert topup.method == TopUpMethod.ZARINPAL
        assert topup.authority == "A777"
        assert topup.start_url.endswith("A777")
        assert topup.status == TopUpStatus.PENDING

    def test_a_refused_gateway_leaves_no_row_behind(self, zarinpal) -> None:
        with patch.object(gateways, "_post_json", return_value={"errors": {"code": -9}}):
            with pytest.raises(gateways.GatewayError):
                TopUpService.create(
                    user_id="4242", amount=50_000, platform="telegram", method="gateway"
                )
        assert not TopUp.objects.exists()


# --- receipts and admin decisions ------------------------------------------


class TestReceiptFlow:
    """Card receipts: attach, approve (credit once), reject (credit never)."""

    def _start(self, user_id: str = "4242") -> TopUp:
        return TopUpService.create(
            user_id=user_id, amount=50_000, platform="telegram", method="card"
        )

    def test_receipt_moves_it_to_the_admin_queue(self, env, card, notify) -> None:
        topup = self._start()
        TopUpService.attach_receipt(
            topup_id=topup.pk,
            user_id="4242",
            filename="receipt.png",
            data=_receipt_image(),
            mime_type="image/png",
        )
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.RECEIPT
        assert bool(topup.receipt_image) is True
        # The owner and the owner-of-the-bot were both told about it.
        notified = [call.args[0] for call in notify.return_value.send_message.call_args_list]
        assert "4242" in notified

    def test_receipt_requires_verified_image_content(self, env, card) -> None:
        topup = self._start()
        with pytest.raises(TopUpError):
            TopUpService.attach_receipt(
                topup_id=topup.pk,
                user_id="4242",
                filename="receipt.png",
                data=b"not an image",
                mime_type="image/png",
            )
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.PENDING

    def test_receipt_rejects_mime_content_mismatch(self, env, card) -> None:
        topup = self._start()
        with pytest.raises(TopUpError):
            TopUpService.attach_receipt(
                topup_id=topup.pk,
                user_id="4242",
                filename="receipt.jpg",
                data=_receipt_image("PNG"),
                mime_type="image/jpeg",
            )
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.PENDING

    def test_unsupported_document_mime_is_refused(self, env, card) -> None:
        topup = self._start()
        with pytest.raises(TopUpError):
            TopUpService.attach_receipt(
                topup_id=topup.pk,
                user_id="4242",
                filename="receipt.pdf",
                data=_receipt_image("PNG"),
                mime_type="application/pdf",
            )
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.PENDING

    def test_receipt_notification_contains_the_actual_attachment(self, env, card, notify) -> None:
        topup = self._start()
        payload = _receipt_image()
        TopUpService.attach_receipt(
            topup_id=topup.pk,
            user_id="4242",
            filename="receipt.png",
            data=payload,
            mime_type="image/png",
        )
        notify.return_value.send_photo.assert_called_once()
        args = notify.return_value.send_photo.call_args.args
        assert args[0] == ADMIN
        assert args[1] == payload
        assert f"#{topup.pk}" in args[2]
        assert notify.return_value.send_inline_keyboard.called

    def test_receipt_notifies_default_reviewers_but_not_restricted_admins(
        self, env, card, notify
    ) -> None:
        from apps.adminpanel.services import AdminService

        AdminService.add_sub_admin(
            user_id="31337", added_by=ADMIN, permissions="", platform="telegram"
        )
        AdminService.add_sub_admin(
            user_id="31338", added_by=ADMIN, permissions="", platform="telegram"
        )
        AdminService.set_permissions(
            user_id="31338", permissions=["users.view"], platform="telegram"
        )
        topup = self._start()
        TopUpService.attach_receipt(
            topup_id=topup.pk,
            user_id="4242",
            filename="receipt.png",
            data=_receipt_image(),
        )

        recipients = {call.args[0] for call in notify.return_value.send_photo.call_args_list}
        assert recipients == {ADMIN, "31337"}
        notified_inline = {
            call.args[0] for call in notify.return_value.send_inline_keyboard.call_args_list
        }
        assert notified_inline == recipients

    def test_failed_notification_keeps_receipt_recoverable(self, env, card, notify) -> None:
        notify.return_value.send_photo.side_effect = RuntimeError("Telegram unavailable")
        topup = self._start()
        TopUpService.attach_receipt(
            topup_id=topup.pk, user_id="4242", filename="receipt.png", data=_receipt_image()
        )
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.RECEIPT
        assert bool(topup.receipt_image) is True

        notify.return_value.send_photo.side_effect = None
        assert TopUpService.retry_receipt_notification(topup=topup) is True

    def test_missing_admin_recipient_keeps_the_receipt(
        self, env, card, notify, monkeypatch
    ) -> None:
        monkeypatch.delenv("TELEGRAM_ADMIN_USER_ID", raising=False)
        topup = self._start()
        TopUpService.attach_receipt(
            topup_id=topup.pk, user_id="4242", filename="receipt.png", data=_receipt_image()
        )
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.RECEIPT
        assert bool(topup.receipt_image) is True
        notify.return_value.send_photo.assert_not_called()

    def test_receipt_from_somebody_else_is_refused(self, env, card) -> None:
        topup = self._start()
        with pytest.raises(TopUpError):
            TopUpService.attach_receipt(
                topup_id=topup.pk,
                user_id="999",
                filename="receipt.png",
                data=_receipt_image(),
            )

    def test_receipt_of_an_unknown_row_is_refused(self, env, card) -> None:
        with pytest.raises(TopUpError):
            TopUpService.attach_receipt(
                topup_id=424242, user_id="4242", filename="receipt.png", data=_receipt_image()
            )

    def test_approve_credits_the_wallet_exactly_once(self, env, card, notify) -> None:
        topup = self._start()
        TopUpService.attach_receipt(
            topup_id=topup.pk, user_id="4242", filename="receipt.png", data=_receipt_image()
        )

        first, _ = TopUpService.approve(topup_id=topup.pk, reviewer=ADMIN)
        second, _ = TopUpService.approve(topup_id=topup.pk, reviewer=ADMIN)

        assert first is not None and second is not None
        assert balance("4242") == 50_000

    def test_approve_needs_a_receipt_first(self, env, card, notify) -> None:
        topup = self._start()
        _, message = TopUpService.approve(topup_id=topup.pk, reviewer=ADMIN)
        assert "رسید" in message
        assert balance("4242") == 0

    def test_wallet_failure_does_not_mark_topup_paid(self, env, card, notify) -> None:
        topup = self._start()
        TopUpService.attach_receipt(
            topup_id=topup.pk, user_id="4242", filename="receipt.png", data=_receipt_image()
        )
        with patch.object(WalletService, "deposit", side_effect=RuntimeError("ledger down")):
            _, message = TopUpService.approve(topup_id=topup.pk, reviewer=ADMIN)
        topup.refresh_from_db()
        assert "درخواست در وضعیت انتظار" in message
        assert topup.status == TopUpStatus.RECEIPT
        assert balance("4242") == 0

    def test_concurrent_approval_attempts_credit_once(self, env, card, notify) -> None:
        from apps.adminpanel.models import AdminRole, AdminUser

        AdminUser.objects.create(
            user_id="31337",
            platform="telegram",
            role=AdminRole.SUB,
            permissions=["payments.manage"],
        )
        topup = self._start()
        TopUpService.attach_receipt(
            topup_id=topup.pk, user_id="4242", filename="receipt.png", data=_receipt_image()
        )

        def attempt(reviewer: str):
            """Attempt once; SQLite can report a transient table lock."""
            try:
                return TopUpService.approve(topup_id=topup.pk, reviewer=reviewer)
            except OperationalError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            initial = list(pool.map(attempt, [ADMIN, "31337"]))
        results = [*initial]
        results.extend(
            attempt(reviewer)
            for reviewer, result in zip([ADMIN, "31337"], initial, strict=True)
            if result is None
        )
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.PAID
        assert balance("4242") == 50_000
        successful = [result for result in results if result is not None]
        assert sum("به کیف پول اضافه شد" in message for _row, message in successful) == 1

    def test_reject_never_credits(self, env, card, notify) -> None:
        topup = self._start()
        TopUpService.attach_receipt(
            topup_id=topup.pk, user_id="4242", filename="receipt.png", data=_receipt_image()
        )
        TopUpService.reject(topup_id=topup.pk, reviewer=ADMIN, reason="مبلغ نادرست")
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.REJECTED
        assert balance("4242") == 0

    def test_unknown_row_is_reported(self, env, card) -> None:
        assert TopUpService.approve(topup_id=1, reviewer=ADMIN)[0] is None
        assert TopUpService.reject(topup_id=1, reviewer=ADMIN)[0] is None

    def test_decision_buttons_carry_both_actions(self) -> None:
        labels = [label for label, _ in decision_buttons(5)]
        data = [cb for _, cb in decision_buttons(5)]
        assert len(labels) == 2
        assert data == ["top:ok:5", "top:no:5"]


# --- gateway settlement ----------------------------------------------------


class TestGatewaySettlement:
    """The redirect settles the payment — through the gateway, exactly once."""

    def _pending(self) -> TopUp:
        payload = {"data": {"authority": "A555", "start_url": "https://x/StartPay/A555"}}
        with patch.object(gateways, "_post_json", return_value=payload):
            return TopUpService.create(
                user_id="4242", amount=120_000, platform="telegram", method="gateway"
            )

    def test_verify_success_credits_the_wallet(self, zarinpal) -> None:
        topup = self._pending()
        verify = {"data": {"code": 100, "ref_id": "R-1", "message": "ok"}}
        with patch.object(gateways, "_post_json", return_value=verify):
            _, credited = TopUpService.complete_gateway(topup=topup)
        assert credited is True
        assert balance("4242") == 120_000
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.PAID
        assert topup.gateway_ref == "R-1"

    def test_replayed_callback_credits_only_once(self, zarinpal) -> None:
        topup = self._pending()
        verify = {"data": {"code": 101, "ref_id": "R-1", "message": "ok"}}
        with patch.object(gateways, "_post_json", return_value=verify):
            TopUpService.complete_gateway(topup=topup)
            topup.refresh_from_db()
            _, credited = TopUpService.complete_gateway(topup=topup)
        assert credited is False
        assert balance("4242") == 120_000

    def test_unpaid_gateway_marks_it_expired(self, zarinpal) -> None:
        topup = self._pending()
        verify = {"errors": {"code": -51, "message": "پرداخت انجام نشده"}}
        with patch.object(gateways, "_post_json", return_value=verify):
            with pytest.raises(TopUpError):
                TopUpService.complete_gateway(topup=topup)
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.EXPIRED
        assert balance("4242") == 0

    def test_callback_without_a_payment_id_redirects_as_unknown(self, env) -> None:
        response = Client().get(f"{CALLBACK}?Status=OK")
        assert response.status_code == 302
        assert "result=unknown" in response["Location"]

    def test_callback_for_an_unknown_authority_is_unknown(self, env) -> None:
        response = Client().get(f"{CALLBACK}?Authority=NOPE&Status=OK")
        assert response.status_code == 302
        assert "result=unknown" in response["Location"]

    def test_card_rows_never_settle_through_the_gateway(self, env, card) -> None:
        topup = TopUpService.create(
            user_id="4242", amount=50_000, platform="telegram", method="card"
        )
        response = Client().get(f"{CALLBACK}?id={topup.authority or 'x'}&status=100")
        assert "result=unknown" in response["Location"]
        assert balance("4242") == 0

    def test_successful_redirect_credits_and_lands_on_the_screen(self, zarinpal) -> None:
        topup = self._pending()
        verify = {"data": {"code": 100, "ref_id": "R-9", "message": "ok"}}
        with patch.object(gateways, "_post_json", return_value=verify):
            response = Client().get(f"{CALLBACK}?Authority={topup.authority}&Status=OK")
        assert response.status_code == 302
        location = response["Location"]
        assert "#/topup" in location
        assert "result=success" in location
        assert balance("4242") == 120_000

    def test_gateway_failure_redirects_as_failed_without_crediting(self, zarinpal) -> None:
        topup = self._pending()
        verify = {"errors": {"code": -51, "message": "پرداخت انجام نشده"}}
        with patch.object(gateways, "_post_json", return_value=verify):
            response = Client().get(f"{CALLBACK}?Authority={topup.authority}&Status=OK")
        assert "result=failed" in response["Location"]
        assert balance("4242") == 0

    def test_a_second_redirect_does_not_double_credit(self, zarinpal) -> None:
        topup = self._pending()
        verify = {"data": {"code": 100, "ref_id": "R-1", "message": "ok"}}
        with patch.object(gateways, "_post_json", return_value=verify):
            Client().get(f"{CALLBACK}?Authority={topup.authority}&Status=OK")
            response = Client().get(f"{CALLBACK}?Authority={topup.authority}&Status=OK")
        assert "result=success" in response["Location"]
        assert balance("4242") == 120_000


# --- admin permission boundary ---------------------------------------------


class TestDecisionPermissions:
    """Only the owner or a ``wallet``-holding admin may press the buttons."""

    def _press(self, data: str, user_id: str) -> MagicMock:
        from apps.payments.commands import handle_topup_decision

        connector = MagicMock()
        with patch("apps.platforms.registry.get_connector", return_value=connector):
            handle_topup_decision(
                platform="telegram",
                callback_data=data,
                callback_query_id="cb",
                user_id=user_id,
                chat_id="7",
            )
        return connector

    def _receipt_topup(self) -> TopUp:
        CardInfo.objects.create(
            card_number="6037000000000000",
            card_holder="نویدیا",
            bank_name="ملی",
            is_active=True,
        )
        topup = TopUpService.create(
            user_id="4242", amount=50_000, platform="telegram", method="card"
        )
        TopUpService.attach_receipt(
            topup_id=topup.pk, user_id="4242", filename="receipt.png", data=_receipt_image()
        )
        return topup

    def test_a_plain_user_cannot_approve(self, env) -> None:
        topup = self._receipt_topup()
        connector = self._press(f"top:ok:{topup.pk}", "4242")
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.RECEIPT
        assert balance("4242") == 0
        assert "دسترسی" in connector.answer_callback_query.call_args[0][1]

    def test_the_owner_approves(self, env) -> None:
        topup = self._receipt_topup()
        connector = self._press(f"top:ok:{topup.pk}", ADMIN)
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.PAID
        assert balance("4242") == 50_000
        assert connector.answer_callback_query.called

    def test_a_sub_admin_without_payment_permission_cannot_approve(self, env) -> None:
        from apps.adminpanel.services import AdminService

        AdminService.add_sub_admin(
            user_id="31337", added_by=ADMIN, permissions="", platform="telegram"
        )
        AdminService.set_permissions(
            user_id="31337", permissions=["users.view"], platform="telegram"
        )
        topup = self._receipt_topup()
        self._press(f"top:ok:{topup.pk}", "31337")
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.RECEIPT
        assert balance("4242") == 0

    def test_a_sub_admin_with_payment_permission_approves(self, env) -> None:
        from apps.adminpanel.models import AdminRole, AdminUser

        AdminUser.objects.create(
            user_id="31337",
            platform="telegram",
            role=AdminRole.SUB,
            permissions=["payments.manage"],
        )
        topup = self._receipt_topup()
        self._press(f"top:ok:{topup.pk}", "31337")
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.PAID
        assert balance("4242") == 50_000

    def test_rejection_needs_the_same_permission(self, env) -> None:
        topup = self._receipt_topup()
        self._press(f"top:no:{topup.pk}", "4242")
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.RECEIPT


# --- Mini App endpoints ----------------------------------------------------


class TestWebAppEndpoints:
    """The ``#/topup`` screen's API: auth, creation, receipt, listing."""

    @pytest.fixture
    def client(self):
        return Client()

    def _auth(self) -> str:
        return make_init_data(4242, token=TOKEN)

    def test_unauthenticated_requests_are_rejected(self, client, env) -> None:
        response = client.post(
            "/api/v1/webapp/topup/",
            data=json.dumps({"amount": 50_000}),
            content_type="application/json",
        )
        assert response.status_code == 403

    def test_tampered_init_data_is_rejected(self, client, env) -> None:
        response = client.post(
            "/api/v1/webapp/topup/",
            data=json.dumps(
                {"init_data": make_init_data(4242, token=TOKEN, tamper=True), "amount": 50_000}
            ),
            content_type="application/json",
        )
        assert response.status_code == 403

    def test_create_card_topup(self, client, env, card, notify) -> None:
        response = client.post(
            "/api/v1/webapp/topup/",
            data=json.dumps({"init_data": self._auth(), "amount": 75_000, "method": "card"}),
            content_type="application/json",
        )
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True
        assert body["topup"]["amount"] == 75_000
        assert body["topup"]["payment_url"] == ""
        assert body["config"]["card"]["number"] == card.card_number
        assert TopUp.objects.filter(user_id="4242", status=TopUpStatus.PENDING).exists()

    def test_create_with_a_gateway_returns_the_payment_url(self, client, zarinpal) -> None:
        payload = {"data": {"authority": "A1", "start_url": "https://x/StartPay/A1"}}
        with patch.object(gateways, "_post_json", return_value=payload):
            response = client.post(
                "/api/v1/webapp/topup/",
                data=json.dumps({"init_data": self._auth(), "amount": 60_000, "method": "gateway"}),
                content_type="application/json",
            )
        assert response.status_code == 200
        assert response.json()["topup"]["payment_url"].endswith("/A1")

    def test_bad_amount_is_a_client_error(self, client, env, card) -> None:
        response = client.post(
            "/api/v1/webapp/topup/",
            data=json.dumps({"init_data": self._auth(), "amount": 1}),
            content_type="application/json",
        )
        assert response.status_code == 400
        assert response.json()["ok"] is False

    def test_gateway_refusal_is_reported_as_unpayable(self, client, zarinpal) -> None:
        with patch.object(gateways, "_post_json", return_value={"errors": {"code": -9}}):
            response = client.post(
                "/api/v1/webapp/topup/",
                data=json.dumps({"init_data": self._auth(), "amount": 60_000}),
                content_type="application/json",
            )
        assert response.status_code == 402
        assert not TopUp.objects.exists()

    def test_list_returns_config_and_history(self, client, env, card) -> None:
        TopUpService.create(user_id="4242", amount=50_000, platform="telegram", method="card")
        response = client.post(
            "/api/v1/webapp/topup/list/",
            data=json.dumps({"init_data": self._auth()}),
            content_type="application/json",
        )
        body = response.json()
        assert body["ok"] is True
        assert body["config"]["min_amount"] == MIN_TOPUP_AMOUNT
        assert len(body["topups"]) == 1
        assert body["topups"][0]["status"] == "pending"

    def test_receipt_upload_moves_it_to_the_queue(self, client, env, card, notify) -> None:
        topup = TopUpService.create(
            user_id="4242", amount=50_000, platform="telegram", method="card"
        )
        upload = SimpleUploadedFile("r.jpg", _receipt_image("JPEG"), content_type="image/jpeg")
        response = client.post(
            "/api/v1/webapp/topup/receipt/",
            data={"init_data": self._auth(), "topup_id": str(topup.pk), "receipt": upload},
        )
        assert response.status_code == 200
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.RECEIPT

    def test_receipt_without_a_file_is_refused(self, client, env, card) -> None:
        topup = TopUpService.create(
            user_id="4242", amount=50_000, platform="telegram", method="card"
        )
        response = client.post(
            "/api/v1/webapp/topup/receipt/",
            data={"init_data": self._auth(), "topup_id": str(topup.pk)},
        )
        assert response.status_code == 400

    def test_receipt_for_another_users_row_is_refused(self, client, env, card) -> None:
        topup = TopUpService.create(
            user_id="999", amount=50_000, platform="telegram", method="card"
        )
        upload = SimpleUploadedFile("r.jpg", _receipt_image("JPEG"), content_type="image/jpeg")
        response = client.post(
            "/api/v1/webapp/topup/receipt/",
            data={"init_data": self._auth(), "topup_id": str(topup.pk), "receipt": upload},
        )
        assert response.status_code == 400

    def test_receipt_for_a_gateway_topup_is_refused(self, client, zarinpal) -> None:
        payload = {"data": {"authority": "A2", "start_url": "https://x/StartPay/A2"}}
        with patch.object(gateways, "_post_json", return_value=payload):
            topup = TopUpService.create(
                user_id="4242", amount=50_000, platform="telegram", method="gateway"
            )
        upload = SimpleUploadedFile("r.jpg", _receipt_image("JPEG"), content_type="image/jpeg")
        response = client.post(
            "/api/v1/webapp/topup/receipt/",
            data={"init_data": self._auth(), "topup_id": str(topup.pk), "receipt": upload},
        )
        assert response.status_code == 400


# --- bot side --------------------------------------------------------------


class TestBotCommand:
    """``/topup`` in the chat: instructions, then a receipt that lands."""

    @pytest.fixture(autouse=True)
    def webhook_env(self, monkeypatch):
        """Drive the webhook with the connector replaced by an outbox."""
        from apps.bridge import commands as bridge_commands
        from apps.platforms.base import PlatformFile

        monkeypatch.setenv("ACTIVE_PLATFORM", "telegram")
        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", ADMIN)
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
        bridge_commands._COMMAND_HANDLERS.clear()
        outbox = MagicMock()
        outbox.download_file.return_value = PlatformFile(
            content=_receipt_image("JPEG"),
            filename="r.jpg",
            mime_type="application/octet-stream",
        )
        with patch("apps.platforms.registry.get_connector", return_value=outbox):
            with patch("apps.platforms.telegram.TelegramConnector", return_value=outbox):
                yield outbox
        bridge_commands._COMMAND_HANDLERS.clear()
        PendingTopUp.clear_all()

    @staticmethod
    def _post(update: dict):
        from django.test import Client

        return Client().post(
            "/api/v1/bridge/webhooks/telegram/",
            data=json.dumps(update),
            content_type="application/json",
        )

    @staticmethod
    def _text(text: str, user_id: str = "4242") -> dict:
        return {
            "message": {
                "message_id": 1,
                "text": text,
                "chat": {"id": 77, "type": "private"},
                "from": {"id": int(user_id)},
            }
        }

    @staticmethod
    def _photo(user_id: str = "4242") -> dict:
        return {
            "message": {
                "message_id": 2,
                "chat": {"id": 77, "type": "private"},
                "from": {"id": int(user_id)},
                "photo": [
                    {
                        "file_id": "f1",
                        "file_unique_id": "u1",
                        "width": 10,
                        "height": 10,
                    }
                ],
            }
        }

    def test_topup_without_amount_explains_the_options(self, env, card) -> None:
        response = self._post(self._text("/topup"))
        assert response.status_code == 200
        assert not TopUp.objects.exists()

    def test_topup_with_an_amount_starts_a_card_request(self, env, card, webhook_env) -> None:
        response = self._post(self._text("/topup 50000"))
        assert response.status_code == 200
        topup = TopUp.objects.get()
        assert topup.amount == 50_000
        assert PendingTopUp.get("telegram", "4242") == topup.pk
        message = "\n".join(call.args[1] for call in webhook_env.send_message.call_args_list)
        assert card.card_number in message
        assert card.card_holder in message
        assert f"{topup.amount:,}" in message
        assert "تصویر رسید" in message

    def test_topup_without_card_configuration_does_not_create_pending_request(
        self, env, webhook_env
    ) -> None:
        response = self._post(self._text("/topup 50000"))
        assert response.status_code == 200
        assert not TopUp.objects.exists()
        assert PendingTopUp.get("telegram", "4242") is None
        messages = "\n".join(call.args[1] for call in webhook_env.send_message.call_args_list)
        assert "پرداخت کارت به کارت" in messages
        assert "Card-to-card payment is currently unavailable." in messages

    def test_topup_with_invalid_card_configuration_does_not_create_pending_request(
        self, env, webhook_env
    ) -> None:
        CardInfo.objects.create(card_number="123", card_holder="", is_active=True)
        self._post(self._text("/topup 50000"))
        messages = "\n".join(call.args[1] for call in webhook_env.send_message.call_args_list)

        assert not TopUp.objects.exists()
        assert PendingTopUp.get("telegram", "4242") is None
        assert "ناقص یا نامعتبر" in messages
        assert "Payment card details are invalid" in messages

    def test_the_next_photo_becomes_the_receipt(self, env, card, webhook_env) -> None:
        self._post(self._text("/topup 50000"))
        response = self._post(self._photo())
        assert response.status_code == 200
        topup = TopUp.objects.get()
        assert topup.status == TopUpStatus.RECEIPT
        assert bool(topup.receipt_image) is True
        assert PendingTopUp.get("telegram", "4242") is None
        assert balance() == 0
        assert webhook_env.send_photo.called
        assert webhook_env.send_inline_keyboard.called

    @pytest.mark.parametrize(
        ("mime_type", "image_format", "extension"),
        [("image/jpeg", "JPEG", "jpg"), ("image/png", "PNG", "png")],
    )
    def test_an_image_document_becomes_the_receipt(
        self, env, card, webhook_env, mime_type, image_format, extension
    ) -> None:
        self._post(self._text("/topup 50000"))
        update = self._photo()
        update["message"].pop("photo")
        update["message"]["document"] = {
            "file_id": "document-1",
            "file_name": f"receipt.{extension}",
            "mime_type": mime_type,
            "file_size": 10,
        }
        from apps.platforms.base import PlatformFile

        webhook_env.download_file.return_value = PlatformFile(
            content=_receipt_image(image_format),
            filename=f"receipt.{extension}",
            mime_type="application/octet-stream",
        )
        response = self._post(update)
        assert response.status_code == 200
        topup = TopUp.objects.get()
        assert topup.status == TopUpStatus.RECEIPT
        assert balance() == 0
        assert PendingTopUp.get("telegram", "4242") is None

    def test_missing_document_mime_uses_verified_image_content(
        self, env, card, webhook_env
    ) -> None:
        self._post(self._text("/topup 50000"))
        update = self._photo()
        update["message"].pop("photo")
        update["message"]["document"] = {
            "file_id": "document-no-mime",
            "file_name": "receipt.png",
            "file_size": 10,
        }
        from apps.platforms.base import PlatformFile

        webhook_env.download_file.return_value = PlatformFile(
            content=_receipt_image(),
            filename="receipt.png",
            mime_type="application/octet-stream",
        )
        self._post(update)
        assert TopUp.objects.get().status == TopUpStatus.RECEIPT

    def test_unsupported_document_does_not_consume_pending_request(
        self, env, card, webhook_env
    ) -> None:
        self._post(self._text("/topup 50000"))
        update = self._photo()
        update["message"].pop("photo")
        update["message"]["document"] = {
            "file_id": "document-pdf",
            "file_name": "receipt.pdf",
            "mime_type": "application/pdf",
            "file_size": 10,
        }
        webhook_env.download_file.return_value = MagicMock(
            content=b"%PDF", filename="receipt.pdf", mime_type="application/pdf"
        )
        self._post(update)
        topup = TopUp.objects.get()
        assert topup.status == TopUpStatus.PENDING
        assert PendingTopUp.get("telegram", "4242") == topup.pk

    def test_photo_without_a_pending_topup_stays_a_file(self, env, card) -> None:
        """No pending request → the photo is not silently swallowed as a receipt."""
        response = self._post(self._photo())
        assert response.status_code == 200
        assert not TopUp.objects.exists()
