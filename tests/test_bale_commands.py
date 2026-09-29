"""Tests for Bale command handlers (apps/bridge/commands.py)."""

from unittest.mock import MagicMock, patch

import pytest

from apps.bridge.commands import BaleCommandHandler, handle_command


class TestBaleCommandHandler:
    """Test the BaleCommandHandler's command methods."""

    @pytest.fixture
    def handler(self):
        return BaleCommandHandler()

    @patch.object(BaleCommandHandler, "send_message")
    def test_handle_start(self, mock_send, handler):
        """Test /start sends welcome message."""
        handler.handle_start("chat123", "user456")
        mock_send.assert_called_once()
        assert "خوش‌آمدید" in mock_send.call_args[0][1]

    @patch.object(BaleCommandHandler, "send_message")
    def test_handle_help(self, mock_send, handler):
        """Test /help sends help message."""
        handler.handle_help("chat123", "user456")
        mock_send.assert_called_once()
        assert "راهنمای ربات" in mock_send.call_args[0][1]
        assert "/subscribe" in mock_send.call_args[0][1]

    @patch.object(BaleCommandHandler, "send_message")
    def test_handle_about(self, mock_send, handler):
        """Test /about sends about message."""
        handler.handle_about("chat123", "user456", "/about")
        mock_send.assert_called_once()
        assert "درباره این ربات" in mock_send.call_args[0][1]

    @patch("services.chat.ChatService.clear_history")
    @patch.object(BaleCommandHandler, "send_message")
    def test_handle_reset(self, mock_send, mock_clear, handler):
        """Test /reset clears history and confirms."""
        mock_clear.return_value = 5
        handler.handle_reset("chat123", "user456", "/reset")
        mock_clear.assert_called_once_with(platform="bale", platform_user_id="user456")
        mock_send.assert_called_once()
        assert "پاک شد" in mock_send.call_args[0][1]
        assert "5" in mock_send.call_args[0][1]


class TestHandleCommandRouting:
    """Test that handle_command routes correctly."""

    @patch("apps.bridge.commands.get_command_handler")
    def test_handle_command_routes_to_bale(self, mock_get_handler):
        """handle_command should return True for Bale commands."""
        mock_handler = MagicMock()
        mock_get_handler.return_value = mock_handler

        result = handle_command("bale", "chat123", "user456", "/start")
        assert result is True
        mock_handler.handle_command.assert_called_once_with("chat123", "user456", "/start")

    @patch("apps.bridge.commands.get_command_handler")
    def test_handle_command_unknown_platform(self, mock_get_handler):
        """Unknown platform returns False."""
        mock_get_handler.return_value = None
        result = handle_command("whatsapp", "chat123", "user456", "/start")
        assert result is False

    @patch("apps.bridge.commands.get_command_handler")
    def test_handle_command_non_command_text(self, mock_get_handler):
        """Non-command text returns False."""
        mock_handler = MagicMock()
        mock_get_handler.return_value = mock_handler

        result = handle_command("bale", "chat123", "user456", "hello")
        assert result is False
        mock_handler.handle_command.assert_not_called()
