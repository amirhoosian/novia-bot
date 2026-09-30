"""Tests for the HTML safety net (apps/platforms/html_safe.py).

Telegram's HTML parser only accepts a handful of tags; a usage placeholder
such as ``<شناسه>`` would otherwise reject the entire message with
*400 Bad Request: can't parse entities*.
"""

from unittest.mock import MagicMock, patch

import pytest

from apps.platforms.html_safe import ALLOWED_TAGS, find_unsafe_tags, sanitize_html


@pytest.fixture(autouse=True)
def tg_env(monkeypatch):
    """Give the connector a usable Telegram token."""
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:TEST")
    monkeypatch.setenv("TELEGRAM_API_BASE", "https://api.telegram.org")


class TestSanitizeHtml:
    """The whitelist survives; everything else becomes literal text."""

    def test_sanitize_html_keeps_bold(self) -> None:
        """Our own formatting must reach Telegram verbatim."""
        assert sanitize_html("<b>کیف پول</b>") == "<b>کیف پول</b>"
        assert find_unsafe_tags("<b>کیف پول</b>") == []

    def test_sanitize_html_keeps_every_allowed_tag(self) -> None:
        text = (
            "<i>a</i><u>b</u><s>c</s><code>d</code><pre>e</pre>"
            "<a href='https://example.com'>f</a><tg-spoiler>g</tg-spoiler>"
            "<blockquote>h</blockquote>"
        )
        assert sanitize_html(text) == text
        assert find_unsafe_tags(text) == []
        assert ALLOWED_TAGS == {
            "b",
            "i",
            "u",
            "s",
            "code",
            "pre",
            "a",
            "tg-spoiler",
            "blockquote",
        }

    def test_sanitize_html_escapes_persian_placeholders(self) -> None:
        """The placeholder that broke /admin_user_info is now literal text."""
        assert sanitize_html("/admin_user_info <شناسه>") == ("/admin_user_info &lt;شناسه&gt;")
        assert find_unsafe_tags("• /ask <سوال> — پرسش") == ["<سوال>"]

    def test_sanitize_html_escapes_ascii_placeholders(self) -> None:
        assert sanitize_html("<user_id> و <question>") == "&lt;user_id&gt; و &lt;question&gt;"

    def test_sanitize_html_escapes_stray_angle_bracket(self) -> None:
        assert sanitize_html("5 < 6") == "5 &lt; 6"
        assert sanitize_html("<broken") == "&lt;broken"

    def test_sanitize_html_leaves_plain_text_alone(self) -> None:
        assert sanitize_html("متن ساده با «گیومه» و /دستور") == "متن ساده با «گیومه» و /دستور"

    def test_sanitize_html_is_idempotent(self) -> None:
        once = sanitize_html("<s>خط</s> <شناسه>")
        assert sanitize_html(once) == once


class TestSendUnsafeText:
    """The connector must never let an unsafe string crash or 400."""

    @staticmethod
    def _recorder() -> tuple[MagicMock, list[dict]]:
        calls: list[dict] = []

        def post(url, **kwargs):
            calls.append(kwargs.get("json") or {})
            response = MagicMock()
            response.ok = True
            response.json.return_value = {"ok": True, "result": {"message_id": 11}}
            return response

        return MagicMock(side_effect=post), calls

    def test_send_message_with_unsafe_text_does_not_crash(self) -> None:
        from apps.platforms.telegram import TelegramConnector

        post, calls = self._recorder()
        with patch("requests.post", post):
            result = TelegramConnector().send_message("1", "راهنما: /admin_user_info <شناسه>")
        assert result == {"message_id": 11}
        assert calls[0]["text"] == "راهنما: /admin_user_info &lt;شناسه&gt;"
        assert calls[0]["parse_mode"] == "HTML"

    def test_unsafe_text_is_logged_with_the_offending_tag(self, caplog) -> None:
        from apps.platforms.telegram import TelegramConnector

        post, calls = self._recorder()
        with caplog.at_level("WARNING", logger="apps.platforms.telegram"):
            with patch("requests.post", post):
                TelegramConnector().send_message("1", "/start <سوال>")
        assert any("<سوال>" in record.getMessage() for record in caplog.records)
        assert calls[0]["text"] == "/start &lt;سوال&gt;"

    def test_safe_markup_is_not_touched(self) -> None:
        """Inline-keyboard copy keeps its <b> tags and its markup object."""
        from apps.platforms.telegram import TelegramConnector

        post, calls = self._recorder()
        markup = {"inline_keyboard": [[{"text": "بازگشت", "callback_data": "nav:home"}]]}
        with patch("requests.post", post):
            TelegramConnector().send_message_with_markup("1", "<b>منو</b>", markup)
        assert calls[0]["text"] == "<b>منو</b>"
        assert calls[0]["reply_markup"] is markup
