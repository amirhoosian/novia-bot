"""Mandatory channel join: server-side membership check + verify button."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from apps.bridge import join_gate
from apps.bridge.views import BasePlatformWebhookAPIView, TelegramWebhookAPIView
from config.feature_flags import FEATURE_FLAGS

pytestmark = pytest.mark.django_db

CHANNEL = "@novia_channel"


@pytest.fixture
def gate(monkeypatch):
    """Feature on, one channel configured."""
    monkeypatch.setenv("FORCE_JOIN_CHANNELS", f"{CHANNEL}, https://t.me/second")
    monkeypatch.setitem(FEATURE_FLAGS, "FORCE_JOIN", True)
    return join_gate


class TestChannelParsing:
    """``FORCE_JOIN_CHANNELS`` is read, normalised and turned into links."""

    def test_empty_when_unset(self, monkeypatch) -> None:
        monkeypatch.delenv("FORCE_JOIN_CHANNELS", raising=False)
        assert join_gate.required_channels() == []

    def test_separators_accept_latin_and_persian_commas(self, monkeypatch) -> None:
        monkeypatch.setenv("FORCE_JOIN_CHANNELS", "@one، @two , @three")
        assert join_gate.required_channels() == ["@one", "@two", "@three"]

    def test_chat_ref_keeps_username_and_numeric_ids(self) -> None:
        assert join_gate.chat_ref("@novia") == "@novia"
        assert join_gate.chat_ref("-100123") == "-100123"
        assert join_gate.chat_ref("https://t.me/novia") == "@novia"

    def test_invite_url_is_public(self) -> None:
        assert join_gate.invite_url("@novia") == "https://t.me/novia"
        assert join_gate.invite_url("https://t.me/novia/12") == "https://t.me/novia"

    def test_gate_needs_both_the_flag_and_a_channel(self, monkeypatch) -> None:
        monkeypatch.setenv("FORCE_JOIN_CHANNELS", CHANNEL)
        monkeypatch.setitem(FEATURE_FLAGS, "FORCE_JOIN", False)
        assert join_gate.enabled() is False
        monkeypatch.setitem(FEATURE_FLAGS, "FORCE_JOIN", True)
        monkeypatch.delenv("FORCE_JOIN_CHANNELS", raising=False)
        assert join_gate.enabled() is False


class TestMembershipCheck:
    """The verdict comes from ``getChatMember``, never from the client."""

    def _connector(self, status: str) -> MagicMock:
        connector = MagicMock()
        connector.get_chat_member.return_value = {"status": status}
        return connector

    def test_left_member_is_reported_missing(self, gate) -> None:
        with patch("apps.platforms.registry.get_connector", return_value=self._connector("left")):
            assert join_gate.missing_channel("telegram", "42") == CHANNEL

    def test_member_passes(self, gate) -> None:
        with patch("apps.platforms.registry.get_connector", return_value=self._connector("member")):
            assert join_gate.missing_channel("telegram", "42") == ""

    def test_a_platform_without_the_api_lets_everyone_through(self, gate) -> None:
        connector = MagicMock(spec=[])  # no get_chat_member at all
        with patch("apps.platforms.registry.get_connector", return_value=connector):
            assert join_gate.missing_channel("bale", "42") == ""

    def test_an_unreadable_api_lets_the_user_through(self, gate) -> None:
        connector = MagicMock()
        connector.get_chat_member.side_effect = RuntimeError("bot not admin")
        with patch("apps.platforms.registry.get_connector", return_value=connector):
            assert join_gate.missing_channel("telegram", "42") == ""

    def test_gate_keyboard_carries_join_link_and_verify_button(self, gate) -> None:
        buttons = [b for row in join_gate.gate_buttons()["inline_keyboard"] for b in row]
        urls = [b["url"] for b in buttons if "url" in b]
        callbacks = [b["callback_data"] for b in buttons if "callback_data" in b]
        assert urls and all(url.startswith("https://t.me/") for url in urls)
        assert "join:verify" in callbacks
        assert "nav:home" in callbacks


class TestWebhookGate:
    """A non-member is answered with the gate instead of the command."""

    def _view_data(self) -> tuple[TelegramWebhookAPIView, dict]:
        return (
            TelegramWebhookAPIView(),
            {"message": {"chat": {"id": "7"}, "from": {"id": "42"}, "text": "/start"}},
        )

    def test_non_member_is_gated(self, gate) -> None:
        view, data = self._view_data()
        connector = MagicMock()
        connector.get_chat_member.return_value = {"status": "left"}
        with patch("apps.platforms.registry.get_connector", return_value=connector):
            with patch.object(BasePlatformWebhookAPIView, "_notify") as notify:
                assert view._gate_update(data) == "force_join"  # noqa: SLF001
        notify.assert_not_called()

    def test_member_is_not_gated(self, gate) -> None:
        view, data = self._view_data()
        connector = MagicMock()
        connector.get_chat_member.return_value = {"status": "member"}
        with patch("apps.platforms.registry.get_connector", return_value=connector):
            assert view._gate_update(data) == ""  # noqa: SLF001

    def test_gate_is_invisible_until_it_is_switched_on(self, monkeypatch) -> None:
        monkeypatch.delenv("FORCE_JOIN_CHANNELS", raising=False)
        view, data = self._view_data()
        assert view._gate_update(data) == ""  # noqa: SLF001

    def test_maintenance_and_bans_still_win_over_the_gate(self, monkeypatch, gate) -> None:
        from apps.core import bot_settings
        from apps.users.models import UserProfile

        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "9")
        UserProfile.objects.create(platform="telegram", user_id="42", is_banned=True)
        bot_settings.set_maintenance(enabled=True, updated_by="9")
        view, data = self._view_data()
        assert view._gate_update(data) == "maintenance"  # noqa: SLF001

    def test_the_gate_message_is_sent_with_its_keyboard(self, gate) -> None:
        connector = MagicMock()
        with patch("apps.platforms.registry.get_connector", return_value=connector):
            join_gate.send_gate("telegram", "7")
        connector.send_message_with_markup.assert_called_once()
        args = connector.send_message_with_markup.call_args[0]
        assert args[0] == "7"
        assert "عضو" in args[1]
        assert args[2]["inline_keyboard"]


class TestVerifyButton:
    """``[✅ تایید عضویت]`` re-checks membership and rewrites the gate."""

    def test_still_missing_keeps_the_gate(self) -> None:
        connector = MagicMock()
        connector.get_chat_member.return_value = {"status": "left"}
        with patch("apps.platforms.registry.get_connector", return_value=connector):
            with patch.dict("os.environ", {"FORCE_JOIN_CHANNELS": CHANNEL}):
                join_gate.handle_verify(
                    platform="telegram",
                    callback_query_id="cb1",
                    user_id="42",
                    chat_id="7",
                    message_id="5",
                )
        connector.answer_callback_query.assert_called_once()
        assert "عضو" in connector.answer_callback_query.call_args[0][1]
        connector.edit_message_text.assert_not_called()

    def test_now_a_member_rewrites_the_message(self) -> None:
        connector = MagicMock()
        connector.get_chat_member.return_value = {"status": "member"}
        with patch("apps.platforms.registry.get_connector", return_value=connector):
            with patch.dict("os.environ", {"FORCE_JOIN_CHANNELS": CHANNEL}):
                join_gate.handle_verify(
                    platform="telegram",
                    callback_query_id="cb1",
                    user_id="42",
                    chat_id="7",
                    message_id="5",
                )
        connector.edit_message_text.assert_called_once()
        assert "تایید شد" in connector.edit_message_text.call_args[0][2]
