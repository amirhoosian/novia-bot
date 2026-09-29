"""Tests for graceful feature readiness (``@feature_ready`` + /status)."""

from unittest.mock import patch

import pytest

from apps.bridge.commands import BaleCommandHandler
from apps.core.decorators import feature_ready, missing_env_vars
from apps.core.feature_status import FEATURES, FeatureStatus, get_status, status_lines


class _Sender:
    """Minimal stand-in for a CommandHandler."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    def send_message(self, chat_id: str, text: str) -> None:
        self.sent.append(text)


class TestFeatureReady:
    """A missing key must never raise — it sends a friendly message."""

    def test_missing_key_sends_under_dev_message(self) -> None:
        sender = _Sender()

        @feature_ready(["SOME_MISSING_KEY"], "سرویس هوش مصنوعی")
        def handler(self, chat_id: str, user_id: str) -> None:
            self.sent.append("CALLED")

        with patch.dict("os.environ", {}, clear=False):
            import os

            os.environ.pop("SOME_MISSING_KEY", None)
            handler(sender, "1", "2")

        assert sender.sent == ["🚧 سرویس هوش مصنوعی در حال راه‌اندازی است."]

    def test_present_key_runs_the_function(self) -> None:
        sender = _Sender()

        @feature_ready(["AI_API_KEY"], "AI")
        def handler(self, chat_id: str, user_id: str) -> None:
            self.sent.append("CALLED")

        with patch.dict("os.environ", {"AI_API_KEY": "secret"}, clear=False):
            handler(sender, "1", "2")

        assert sender.sent == ["CALLED"]

    def test_missing_env_vars_helper(self) -> None:
        with patch.dict("os.environ", {"A": "1"}, clear=False):
            import os

            os.environ.pop("B", None)
            assert missing_env_vars(["A", "B"]) == ["B"]


class TestStatusCommand:
    """/status reports active / under-dev / disabled for every feature."""

    def test_every_feature_has_a_status(self) -> None:
        for feature in FEATURES:
            assert get_status(feature) in {
                FeatureStatus.ACTIVE,
                FeatureStatus.UNDER_DEV,
                FeatureStatus.DISABLED,
            }

    def test_ai_is_under_dev_without_key(self) -> None:
        import os

        ai = next(f for f in FEATURES if f.key == "ai")
        old = os.environ.pop("AI_API_KEY", None)
        try:
            assert get_status(ai) == FeatureStatus.UNDER_DEV
        finally:
            if old is not None:
                os.environ["AI_API_KEY"] = old

    def test_status_message_is_persian(self) -> None:
        text = "\n".join(status_lines())
        assert "وضعیت سرویس‌ها" in text

    def test_handle_status_sends_report(self) -> None:
        handler = BaleCommandHandler.__new__(BaleCommandHandler)
        sent: list[str] = []
        handler.send_message = lambda chat_id, text: sent.append(text)  # type: ignore[method-assign]
        handler.handle_status("1", "2")
        assert sent and "وضعیت ربات" in sent[0]
        assert "تلگرام" in sent[0]


@pytest.mark.parametrize("command", ["/ask سلام", "/subscribe", "/status"])
def test_commands_never_crash_without_keys(command: str) -> None:
    """Every command answers with a message instead of raising."""
    import os

    handler = BaleCommandHandler.__new__(BaleCommandHandler)
    sent: list[str] = []
    handler.send_message = lambda chat_id, text: sent.append(text)  # type: ignore[method-assign]
    saved = {k: os.environ.pop(k, None) for k in ("AI_API_KEY", "BALE_PROVIDER_TOKEN")}
    try:
        handler.handle_command("1", "2", command)
    finally:
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v
    assert sent, f"{command} produced no message"
