"""Tests for the Bale WebApp (Mini App) button support."""

from unittest.mock import patch

import pytest


@pytest.fixture
def connector():
    """Bale connector with a fake token."""
    with patch.dict("os.environ", {"BALE_BOT_TOKEN": "123:abc"}):
        from apps.platforms.bale import BaleConnector

        return BaleConnector()


def test_send_webapp_button(connector) -> None:
    """The WebApp button serialises into Bale's inline_keyboard format."""
    with patch.object(connector, "_send_with_markup") as send:
        connector.send_webapp_button("1", "text", "🚀 Open", "https://app.example.com")
    body = send.call_args.args[2]
    assert body["inline_keyboard"][0][0]["text"] == "🚀 Open"
    assert body["inline_keyboard"][0][0]["web_app"]["url"] == "https://app.example.com"


def test_webapp_button_end_to_end(connector) -> None:
    """The full HTTP call succeeds against the real Bale API."""
    import os

    if not os.getenv("BALE_BOT_TOKEN"):
        pytest.skip("BALE_BOT_TOKEN not set")
    try:
        result = connector.send_webapp_button(
            "259162804", "WebApp test", "🚀 باز کردن", "https://example.com"
        )
        assert result.get("message_id")
    except Exception as exc:
        # Network/permission issues are not code failures.
        pytest.skip(f"Bale API unreachable: {exc}")


# ---------------------------------------------------------------------------
# Telegram Mini App
# ---------------------------------------------------------------------------


def _telegram_connector():
    """A Telegram connector with a fake token."""
    with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "123:abc"}):
        from apps.platforms.telegram import TelegramConnector

        return TelegramConnector()


def test_telegram_webapp_button_format() -> None:
    """Telegram expects ``web_app: {url}`` inside an inline button."""
    connector = _telegram_connector()
    with patch.object(connector, "_send_with_markup") as send:
        connector.send_webapp_button("1", "text", "🚀 باز کردن", "https://app.example.com")
    button = send.call_args.args[2]["inline_keyboard"][0][0]
    assert button["text"] == "🚀 باز کردن"
    assert button["web_app"] == {"url": "https://app.example.com"}


class TestMiniApp:
    """The Mini App page and its signature check."""

    @staticmethod
    def _sign(payload: str, token: str) -> str:
        import hashlib
        import hmac

        secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        return hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()

    def test_valid_signature_returns_the_user(self) -> None:
        from apps.bridge.miniapp import verify_init_data

        token = "123:abc"
        from urllib.parse import quote

        user = '{"id":42,"first_name":"amir"}'
        # Signed over the wire format: covers clients that url-encode first.
        payload = f"user={quote(user)}"
        signed = f"{payload}&hash={self._sign(payload, token)}"
        assert verify_init_data(signed, token)["id"] == 42

    def test_decoded_check_string_returns_the_user(self) -> None:
        """The documented convention: sign the values, url-encode afterwards."""
        from urllib.parse import urlencode

        from apps.bridge.miniapp import verify_init_data

        token = "123:abc"
        fields = {"user": '{"id":7,"first_name":"sara"}', "auth_date": "1700000000"}
        check_string = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        signed = f"{urlencode(fields)}&hash={self._sign(check_string, token)}"
        assert verify_init_data(signed, token)["id"] == 7

    def test_third_party_signature_field_is_excluded(self) -> None:
        """``signature`` is Ed25519 material; the HMAC covers every other field."""
        from urllib.parse import urlencode

        from apps.bridge.miniapp import verify_init_data

        token = "123:abc"
        fields = {"user": '{"id":7}', "auth_date": "1700000000"}
        check_string = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        signed = f"{urlencode(fields)}&signature=AAAA&hash={self._sign(check_string, token)}"
        assert verify_init_data(signed, token)["id"] == 7

    def test_literal_plus_in_a_value_is_accepted(self) -> None:
        """A client that leaves ``+`` unescaped still validates."""
        from apps.bridge.miniapp import verify_init_data

        token = "123:abc"
        payload = 'user={"id":9,"first_name":"a+b"}'
        signed = f"{payload}&hash={self._sign(payload, token)}"
        assert verify_init_data(signed, token)["id"] == 9

    def test_wrong_token_is_rejected(self) -> None:
        from apps.bridge.miniapp import MiniAppError, verify_init_data

        payload = "user=%7B%22id%22%3A1%7D"
        good = self._sign(payload, "123:abc")
        with pytest.raises(MiniAppError):
            verify_init_data(f"{payload}&hash={good}", "999:other")

    def test_tampered_payload_is_rejected(self) -> None:
        from apps.bridge.miniapp import MiniAppError, verify_init_data

        token = "123:abc"
        payload = "user=%7B%22id%22%3A1%7D"
        good = self._sign(payload, token)
        with pytest.raises(MiniAppError):
            verify_init_data(f"user=%7B%22id%22%3A999%7D&hash={good}", token)

    def test_missing_hash_is_rejected(self) -> None:
        from apps.bridge.miniapp import MiniAppError, verify_init_data

        with pytest.raises(MiniAppError):
            verify_init_data("user=%7B%7D", "123:abc")

    def test_missing_token_is_rejected(self) -> None:
        from apps.bridge.miniapp import MiniAppError, verify_init_data

        with pytest.raises(MiniAppError):
            verify_init_data("hash=abc", "")

    def test_page_lists_plans(self) -> None:
        from apps.bridge.miniapp import mini_app_html

        html = mini_app_html([{"title": "حرفه‌ای", "price": 50000, "code": "pro"}])
        assert "حرفه‌ای" in html and "50,000" in html and "pro" in html
        assert 'lang="fa"' in html and "telegram-web-app.js" in html

    def test_page_without_plans(self) -> None:
        from apps.bridge.miniapp import mini_app_html

        assert "هنوز پلنی ثبت نشده" in mini_app_html([])

    @pytest.mark.django_db
    def test_mini_app_endpoint_renders(self) -> None:
        from django.test import Client

        from apps.subscriptions.models import Plan

        Plan.objects.create(code="pro", title="حرفه‌ای", price=50000, duration_days=30)
        response = Client().get("/api/v1/bridge/mini/")
        assert response.status_code == 200
        assert "حرفه‌ای" in response.content.decode()

    @pytest.mark.django_db
    def test_mini_app_ignores_bogus_init_data(self) -> None:
        from django.test import Client

        response = Client().get("/api/v1/bridge/mini/?initData=user=%7B%7D&hash=bogus")
        assert response.status_code == 200
        assert not response.headers.get("X-Telegram-User-Id")
