"""Bale is disabled, but every line of its code is still there."""

import json

import pytest
from django.test import Client

pytestmark = pytest.mark.django_db

BALE_URL = "/api/v1/bridge/webhooks/bale/"
TG_URL = "/api/v1/bridge/webhooks/telegram/"

UPDATE = {
    "update_id": 1,
    "message": {
        "message_id": 1,
        "from": {"id": 259162804},
        "chat": {"id": 259162804, "type": "private"},
        "date": 1700000000,
        "text": "/start",
    },
}


def post(url, payload=None):
    """POST an update to a webhook."""
    return Client().post(url, data=json.dumps(payload or UPDATE), content_type="application/json")


class TestBaleIsOff:
    """Bale refuses politely instead of processing updates."""

    @pytest.fixture(autouse=True)
    def disabled(self, monkeypatch):
        monkeypatch.setenv("BALE_ENABLED", "false")

    def test_webhook_returns_the_notice(self) -> None:
        response = post(BALE_URL)
        assert response.status_code == 200
        assert response.json() == {"ok": True, "note": "Bale disabled — use Telegram"}

    def test_endpoint_is_still_registered(self) -> None:
        """Disabling must not unregister the route — it stays ready to switch back."""
        from django.urls import resolve

        assert resolve(BALE_URL).view_name == "bridge-webhook-bale"

    def test_connector_is_refused(self) -> None:
        from apps.platforms.base import PlatformConnectorError
        from apps.platforms.registry import get_connector

        with pytest.raises(PlatformConnectorError):
            get_connector("bale")

    def test_no_handler_is_registered(self) -> None:
        from apps.bridge import commands as bridge_commands
        from apps.bridge.commands import get_command_handler

        bridge_commands._COMMAND_HANDLERS.clear()
        assert get_command_handler("bale") is None

    def test_telegram_still_works(self, monkeypatch) -> None:
        """Disabling Bale must not disturb Telegram."""

        class Out:
            def __init__(self):
                self.messages = []

            def send_message(self, chat_id, text):
                self.messages.append(text)
                return {"message_id": 1}

            def send_message_with_markup(self, chat_id, text, markup):
                self.messages.append(text)
                return {"message_id": 1}

        out = Out()
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:TEST")
        with patch_connector(out):
            post(TG_URL)
        assert out.messages, "Telegram stopped answering"


def patch_connector(out):
    """Patch every connector access point with a stub."""
    from unittest.mock import patch

    return patch.multiple(
        "apps.platforms.registry",
        get_connector=lambda platform: out,
    )


class TestReEnable:
    """Flipping the flag brings Bale straight back."""

    def test_bale_works_again_when_enabled(self, monkeypatch) -> None:
        monkeypatch.setenv("BALE_ENABLED", "true")
        from apps.bridge import commands as bridge_commands
        from apps.bridge.commands import get_command_handler

        bridge_commands._COMMAND_HANDLERS.clear()
        handler = get_command_handler("bale")
        assert handler is not None
        assert handler.platform_name == "bale"
        bridge_commands._COMMAND_HANDLERS.clear()

    def test_default_is_enabled_when_unset(self, monkeypatch) -> None:
        from apps.core.permissions import platform_enabled

        monkeypatch.delenv("BALE_ENABLED", raising=False)
        assert platform_enabled("bale") is True

    def test_platform_enabled_helper(self, monkeypatch) -> None:
        from apps.core.permissions import platform_enabled

        monkeypatch.setenv("FOO_ENABLED", "false")
        assert platform_enabled("foo") is False
        monkeypatch.setenv("FOO_ENABLED", "true")
        assert platform_enabled("foo") is True


class TestCodeIsIntact:
    """The Bale code itself must not be deleted."""

    def test_connector_class_exists(self) -> None:
        from apps.platforms.bale import BaleConnector

        assert hasattr(BaleConnector, "send_invoice")
        assert hasattr(BaleConnector, "answer_pre_checkout_query")
        assert hasattr(BaleConnector, "set_webhook")

    def test_payments_code_exists(self) -> None:
        from apps.payments.services import BalePaymentService

        for method in (
            "sendInvoice",
            "answerPreCheckoutQuery",
            "successful_payment",
            "inquireTransaction",
        ):
            assert hasattr(BalePaymentService, method)

    def test_models_exist(self) -> None:
        from apps.payments.models import Payment
        from apps.wallet.models import Wallet

        assert Payment._meta.db_table == "payments"
        assert Wallet._meta.db_table == "wallets"
