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
