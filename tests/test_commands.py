"""Tests for the command handler registry (apps/bridge/commands.py)."""

from unittest.mock import patch

from apps.bridge.commands import (
    BaleCommandHandler,
    TelegramCommandHandler,
    get_command_handler,
    handle_command,
)


def test_registry_returns_telegram_handler() -> None:
    """Telegram is the primary platform, so it must resolve to a handler."""
    from apps.bridge import commands as bridge_commands

    bridge_commands._COMMAND_HANDLERS.clear()
    handler = get_command_handler("telegram")
    assert isinstance(handler, TelegramCommandHandler)
    bridge_commands._COMMAND_HANDLERS.clear()


def test_bale_is_disabled_by_default() -> None:
    """[DISABLED:BALE] No Bale handler while BALE_ENABLED is false."""
    from apps.bridge import commands as bridge_commands

    bridge_commands._COMMAND_HANDLERS.clear()
    assert get_command_handler("bale") is None


def test_bale_handler_returns_when_re_enabled(monkeypatch) -> None:
    """Re-enabling Bale brings its handler back with no code change."""
    from apps.bridge import commands as bridge_commands

    monkeypatch.setenv("BALE_ENABLED", "true")
    bridge_commands._COMMAND_HANDLERS.clear()
    try:
        assert isinstance(get_command_handler("bale"), BaleCommandHandler)
    finally:
        bridge_commands._COMMAND_HANDLERS.clear()


def test_unknown_platform_has_no_handler() -> None:
    """Unknown platforms must not resolve to a handler."""
    assert get_command_handler("whatsapp") is None


def test_handle_command_routes_start(monkeypatch) -> None:
    """/start must be routed to the platform handler and return True."""
    monkeypatch.setenv("BALE_BOT_TOKEN", "test-token")
    with patch.object(TelegramCommandHandler, "send_message") as send:
        handled = handle_command("telegram", "123", "456", "/start")
    assert handled is True
    send.assert_called_once()
    assert send.call_args[0][0] == "123"


def test_handle_command_ignores_plain_text() -> None:
    """Non-command text must return False (not routed to handlers)."""
    assert handle_command("telegram", "123", "456", "hello") is False


def test_handle_command_unknown_command_still_handled(monkeypatch) -> None:
    """Unknown slash commands are consumed by the registry (return True)."""
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    with patch.object(TelegramCommandHandler, "send_message") as send:
        handled = handle_command("telegram", "123", "456", "/does-not-exist")
    assert handled is True
    send.assert_called_once()
    assert "does-not-exist" in send.call_args[0][1]
