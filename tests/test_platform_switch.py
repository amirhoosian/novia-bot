"""The platform kill switch must fail closed, and both platforms must honour it."""

import json

import pytest
from django.test import Client

from apps.core.permissions import platform_enabled, platform_switch_report

BALE_URL = "/api/v1/bridge/webhooks/bale/"
TG_URL = "/api/v1/bridge/webhooks/telegram/"
HEALTH = "/api/v1/bridge/telegram_healthz/"

UPDATE = {
    "update_id": 1,
    "message": {
        "message_id": 1,
        "from": {"id": 1008962574},
        "chat": {"id": 1008962574, "type": "private"},
        "date": 1700000000,
        "text": "/start",
    },
}


def post(url):
    """POST an update to a webhook."""
    return Client().post(url, data=json.dumps(UPDATE), content_type="application/json")


class TestParsing:
    """Only explicit, recognised values may enable a platform."""

    @pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on", " enabled "])
    def test_truthy_values_enable(self, monkeypatch, value: str) -> None:
        monkeypatch.setenv("BALE_ENABLED", value)
        assert platform_enabled("bale") is True

    @pytest.mark.parametrize("value", ["0", "false", "FALSE", "no", "off", "", "   "])
    def test_falsy_values_disable(self, monkeypatch, value: str) -> None:
        monkeypatch.setenv("BALE_ENABLED", value)
        assert platform_enabled("bale") is False

    @pytest.mark.parametrize("value", ["maybe", "ture", "banana", "2", "y"])
    def test_garbage_fails_closed(self, monkeypatch, value: str, caplog) -> None:
        """A typo must not silently re-enable a deliberately disabled platform."""
        monkeypatch.setenv("BALE_ENABLED", value)
        with caplog.at_level("WARNING"):
            assert platform_enabled("bale") is False
        assert any("not a recognised boolean" in r.message for r in caplog.records)

    def test_unset_uses_the_documented_default(self, monkeypatch) -> None:
        monkeypatch.delenv("BALE_ENABLED", raising=False)
        assert platform_enabled("bale") is True

    def test_case_and_space_insensitive(self, monkeypatch) -> None:
        monkeypatch.setenv("BALE_ENABLED", "  FALSE  ")
        assert platform_enabled("bale") is False

    def test_switch_report(self, monkeypatch) -> None:
        monkeypatch.setenv("BALE_ENABLED", "false")
        monkeypatch.setenv("TELEGRAM_ENABLED", "true")
        assert platform_switch_report() == {"bale": False, "telegram": True}


class TestBaleKillSwitch:
    """Bale is off and says so."""

    @pytest.fixture(autouse=True)
    def off(self, monkeypatch):
        monkeypatch.setenv("BALE_ENABLED", "false")

    def test_webhook_returns_the_notice(self) -> None:
        response = post(BALE_URL)
        assert response.status_code == 200
        assert response.json() == {"ok": True, "note": "Bale disabled — use Telegram"}

    def test_connector_is_refused(self) -> None:
        from apps.platforms.base import PlatformConnectorError
        from apps.platforms.registry import get_connector

        with pytest.raises(PlatformConnectorError):
            get_connector("bale")

    def test_no_command_handler(self) -> None:
        from apps.bridge import commands as bc

        bc._COMMAND_HANDLERS.clear()
        assert bc.get_command_handler("bale") is None

    def test_typo_keeps_it_off(self, monkeypatch) -> None:
        """A typo in the flag must not bring Bale back."""
        monkeypatch.setenv("BALE_ENABLED", "flase")
        assert post(BALE_URL).json()["note"].startswith("Bale disabled")

    def test_reenable_restores_service(self, monkeypatch) -> None:
        monkeypatch.setenv("BALE_ENABLED", "true")
        monkeypatch.setenv("BALE_BOT_TOKEN", "t")
        from apps.bridge import commands as bc

        bc._COMMAND_HANDLERS.clear()
        try:
            assert bc.get_command_handler("bale") is not None
        finally:
            bc._COMMAND_HANDLERS.clear()

    def test_code_still_present(self) -> None:
        from apps.payments.services import BalePaymentService
        from apps.platforms.bale import BaleConnector

        assert hasattr(BaleConnector, "send_invoice")
        assert hasattr(BalePaymentService, "sendInvoice")


class TestTelegramKillSwitch:
    """Telegram has the same switch, for symmetry."""

    def test_disabled_returns_a_notice(self, monkeypatch) -> None:
        monkeypatch.setenv("TELEGRAM_ENABLED", "false")
        response = post(TG_URL)
        assert response.status_code == 200
        assert "disabled" in response.json()["note"]

    def test_enabled_works(self, monkeypatch) -> None:
        monkeypatch.setenv("TELEGRAM_ENABLED", "true")
        assert post(TG_URL).status_code == 200

    def test_health_reports_the_state(self, monkeypatch) -> None:
        monkeypatch.setenv("TELEGRAM_ENABLED", "false")
        body = Client().get(HEALTH).json()
        assert body["enabled"] is False
        assert body["platforms"]["telegram"] is False


class TestStartupChecks:
    """manage.py check surfaces a broken deployment."""

    def _run(self):
        from apps.core.checks import platform_switch_check

        return platform_switch_check()

    def test_warns_when_active_platform_is_off(self, monkeypatch) -> None:
        monkeypatch.setenv("ACTIVE_PLATFORM", "bale")
        monkeypatch.setenv("BALE_ENABLED", "false")
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
        ids = {m.id for m in self._run()}
        assert "nodia.W001.active-platform-disabled" in ids

    def test_warns_when_token_missing(self, monkeypatch) -> None:
        monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
        monkeypatch.setenv("ACTIVE_PLATFORM", "telegram")
        ids = {m.id for m in self._run()}
        assert "nodia.W001.missing-telegram-token" in ids

    def test_lists_disabled_platforms(self, monkeypatch) -> None:
        monkeypatch.setenv("BALE_ENABLED", "false")
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
        ids = {m.id for m in self._run()}
        assert "nodia.W001.platforms-disabled" in ids

    def test_healthy_deployment_is_quiet(self, monkeypatch) -> None:
        monkeypatch.setenv("ACTIVE_PLATFORM", "telegram")
        monkeypatch.setenv("TELEGRAM_ENABLED", "true")
        monkeypatch.setenv("BALE_ENABLED", "true")
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
        assert self._run() == []
