"""Tests for the command handler registry (apps/bridge/commands.py)."""

from unittest.mock import patch

from apps.bridge.commands import BaleCommandHandler, get_command_handler, handle_command


def test_registry_returns_bale_handler() -> None:
    """The Bale platform must resolve to a BaleCommandHandler."""
    handler = get_command_handler("bale")
    assert isinstance(handler, BaleCommandHandler)


def test_unknown_platform_has_no_handler() -> None:
    """Unknown platforms must not resolve to a handler."""
    assert get_command_handler("whatsapp") is None


def test_handle_command_routes_start(monkeypatch) -> None:
    """/start must be routed to the platform handler and return True."""
    monkeypatch.setenv("BALE_BOT_TOKEN", "test-token")
    with patch.object(BaleCommandHandler, "send_message") as send:
        handled = handle_command("bale", "123", "456", "/start")
    assert handled is True
    send.assert_called_once()
    assert send.call_args[0][0] == "123"


def test_handle_command_ignores_plain_text() -> None:
    """Non-command text must return False (not routed to handlers)."""
    assert handle_command("bale", "123", "456", "hello") is False


def test_handle_command_unknown_command_still_handled(monkeypatch) -> None:
    """Unknown slash commands are consumed by the registry (return True)."""
    monkeypatch.setenv("BALE_BOT_TOKEN", "test-token")
    with patch.object(BaleCommandHandler, "send_message") as send:
        handled = handle_command("bale", "123", "456", "/does-not-exist")
    assert handled is True
    send.assert_called_once()
    assert "does-not-exist" in send.call_args[0][1]
