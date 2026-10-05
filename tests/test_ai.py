"""Tests for the AI commands and their graceful degradation."""

from unittest.mock import patch

import pytest

from apps.ai_services import (
    LANGUAGES,
    AICommandError,
    answer,
    split_for_send,
    summarize,
    translate,
)
from apps.bridge.commands import BaleCommandHandler
from apps.files.commands import PendingActionStore

pytestmark = pytest.mark.django_db

UNDER_DEV = "🚧 سرویس هوش مصنوعی در حال راه‌اندازی است."


def make_handler() -> tuple[BaleCommandHandler, list[str]]:
    """Bale handler that records outgoing messages."""
    handler = BaleCommandHandler.__new__(BaleCommandHandler)
    sent: list[str] = []
    handler.send_message = lambda chat_id, text: sent.append(text)  # type: ignore[method-assign]
    return handler, sent


def teardown_function() -> None:
    """Clear the pending-action store between tests."""
    PendingActionStore.clear("telegram", "1")
    PendingActionStore.clear("telegram", "1")


class TestGracefulDisable:
    """A missing AI_API_KEY must never raise."""

    @pytest.mark.parametrize("command", ["/ask سوال من", "/summarize متن", "/translate en متن"])
    def test_commands_report_under_development(self, monkeypatch, command) -> None:
        monkeypatch.delenv("AI_API_KEY", raising=False)
        handler, sent = make_handler()
        handler.handle_command("1", "2", command)
        assert sent and UNDER_DEV in sent[0]

    def test_status_lists_ai_as_under_dev(self, monkeypatch) -> None:
        from apps.core.feature_status import FEATURES, FeatureStatus, get_status

        monkeypatch.delenv("AI_API_KEY", raising=False)
        ai = next(f for f in FEATURES if f.key == "ai")
        assert get_status(ai) == FeatureStatus.UNDER_DEV

    def test_status_is_active_with_key(self, monkeypatch) -> None:
        from apps.core.feature_status import FEATURES, FeatureStatus, get_status

        monkeypatch.setenv("AI_API_KEY", "test")
        ai = next(f for f in FEATURES if f.key == "ai")
        assert get_status(ai) == FeatureStatus.ACTIVE


class TestAIHelpers:
    """The service layer, with the provider mocked."""

    def test_summarize(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_API_KEY", "k")
        with patch("services.ai.AIService.chat") as chat:
            chat.return_value = type("R", (), {"content": "خلاصه"})()
            assert summarize("متن طولانی", "short") == "خلاصه"

    def test_summarize_rejects_empty(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_API_KEY", "k")
        with pytest.raises(AICommandError):
            summarize("   ")

    def test_translate(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_API_KEY", "k")
        with patch("services.ai.AIService.chat") as chat:
            chat.return_value = type("R", (), {"content": "Hello"})()
            assert translate("سلام", "en") == "Hello"

    def test_translate_rejects_unknown_language(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_API_KEY", "k")
        with pytest.raises(AICommandError):
            translate("سلام", "xx")

    def test_languages_table(self) -> None:
        assert "fa" in LANGUAGES
        assert "en" in LANGUAGES

    def test_answer_with_history(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_API_KEY", "k")
        history = [type("M", (), {"role": "user", "content": "قبلی"})()]
        with patch("services.ai.AIService.chat") as chat:
            chat.return_value = type("R", (), {"content": "پاسخ"})()
            assert answer("سوال", history) == "پاسخ"
        assert len(chat.call_args[0][0]) == 3

    def test_provider_error_is_wrapped(self, monkeypatch) -> None:
        from services.ai import AIServiceError

        monkeypatch.setenv("AI_API_KEY", "k")
        with patch("services.ai.AIService.chat", side_effect=AIServiceError("boom")):
            with pytest.raises(AICommandError):
                summarize("متن")

    def test_empty_answer_is_error(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_API_KEY", "k")
        with patch("services.ai.AIService.chat") as chat:
            chat.return_value = type("R", (), {"content": "  "})()
            with pytest.raises(AICommandError):
                summarize("متن")

    def test_split_for_send(self) -> None:
        chunks = split_for_send("x" * 8000)
        assert len(chunks) == 3
        assert "".join(chunks) == "x" * 8000

    def test_split_empty(self) -> None:
        assert split_for_send("") == []


class TestAICommands:
    """The chat-facing behaviour of /ask, /summarize and /translate."""

    def test_ask_with_mocked_provider(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_API_KEY", "k")
        handler, sent = make_handler()
        with patch("services.ai.AIService.chat") as chat:
            chat.return_value = type("R", (), {"content": "پاسخ"})()
            handler.handle_command("1", "2", "/ask پایتون چیه؟")
        assert "پاسخ" in sent[0]

    def test_ask_without_question(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_API_KEY", "k")
        handler, sent = make_handler()
        handler.handle_command("1", "2", "/ask")
        assert "لطفاً سوال" in sent[0]

    def test_ask_provider_error_is_graceful(self, monkeypatch) -> None:
        from services.ai import AIServiceError

        monkeypatch.setenv("AI_API_KEY", "k")
        handler, sent = make_handler()
        with patch("services.ai.AIService.chat", side_effect=AIServiceError("boom")):
            handler.handle_command("1", "2", "/ask سوال")
        assert "خطا" in sent[0]

    def test_summarize_inline(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_API_KEY", "k")
        handler, sent = make_handler()
        with patch("services.ai.AIService.chat") as chat:
            chat.return_value = type("R", (), {"content": "خلاصه متن"})()
            handler.handle_command("1", "2", "/summarize این متن طولانی است")
        assert "خلاصه متن" in sent[0]

    def test_summarize_with_style(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_API_KEY", "k")
        handler, sent = make_handler()
        with patch("services.ai.AIService.chat") as chat:
            chat.return_value = type("R", (), {"content": "خلاصه"})()
            handler.handle_command("1", "2", "/summarize detailed متن")
        assert "خلاصه" in sent[0]

    def test_summarize_waits_for_message(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_API_KEY", "k")
        handler, sent = make_handler()
        handler.handle_command("1", "2", "/summarize")
        assert "متنی که می‌خواهید" in sent[0]
        with patch("services.ai.AIService.chat") as chat:
            chat.return_value = type("R", (), {"content": "خلاصه"})()
            assert handler.handle_pending_text("1", "2", "یک متن بلند") is True
        assert "خلاصه" in sent[1]

    def test_translate_inline(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_API_KEY", "k")
        handler, sent = make_handler()
        with patch("services.ai.AIService.chat") as chat:
            chat.return_value = type("R", (), {"content": "Hello"})()
            handler.handle_command("1", "2", "/translate en سلام")
        assert "Hello" in sent[0]

    def test_translate_usage(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_API_KEY", "k")
        handler, sent = make_handler()
        handler.handle_command("1", "2", "/translate")
        assert "نحوه استفاده" in sent[0]

    def test_translate_unknown_language(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_API_KEY", "k")
        handler, sent = make_handler()
        handler.handle_command("1", "2", "/translate zz متن")
        assert "پشتیبانی نمی‌شود" in sent[0]

    def test_pending_text_without_action(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_API_KEY", "k")
        handler, sent = make_handler()
        assert handler.handle_pending_text("1", "2", "سلام") is False

    def test_history_is_saved(self, monkeypatch) -> None:
        from apps.chat.models import ChatMessage

        monkeypatch.setenv("AI_API_KEY", "k")
        handler, sent = make_handler()
        with patch("services.ai.AIService.chat") as chat:
            chat.return_value = type("R", (), {"content": "پاسخ"})()
            handler.handle_command("1", "2", "/ask سوال تست")
        assert ChatMessage.objects.filter(platform="bale", platform_user_id="2").count() == 2
