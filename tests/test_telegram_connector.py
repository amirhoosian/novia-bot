"""Tests for the Telegram connector (every method, fully mocked)."""

import json
from unittest.mock import MagicMock, patch

import pytest
import requests

from apps.platforms.base import PlatformConnectorError
from apps.platforms.telegram import TelegramConnector


@pytest.fixture(autouse=True)
def tg_env(monkeypatch):
    """Give every test a usable Telegram token."""
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:TEST")
    monkeypatch.setenv("TELEGRAM_API_BASE", "https://api.telegram.org")


@pytest.fixture
def connector() -> TelegramConnector:
    """A configured connector."""
    return TelegramConnector()


class Recorder:
    """Records outbound calls and returns a canned Telegram response."""

    def __init__(self, result=None) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.result = result if result is not None else {"message_id": 11}

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs.get("json") or kwargs.get("data") or {}))
        r = MagicMock()
        r.json.return_value = {"ok": True, "result": self.result}
        return r

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs.get("params") or {}))
        r = MagicMock()
        r.json.return_value = {"ok": True, "result": self.result}
        return r

    @property
    def methods(self) -> list[str]:
        return [c[1].rsplit("/", 1)[-1] for c in self.calls]


class TestConstruction:
    """Token handling and URL building."""

    def test_missing_token_raises(self, monkeypatch) -> None:
        monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
        with pytest.raises(PlatformConnectorError):
            TelegramConnector()

    def test_urls_point_at_telegram(self, connector) -> None:
        assert connector.bot_api_url == "https://api.telegram.org/bot123:TEST"
        assert connector.file_api_url == "https://api.telegram.org/file/bot123:TEST"

    def test_trailing_slash_is_stripped(self, monkeypatch) -> None:
        monkeypatch.setenv("TELEGRAM_API_BASE", "https://api.telegram.org/")
        assert TelegramConnector().bot_api_url.endswith("bot123:TEST")

    def test_platform_name(self, connector) -> None:
        assert connector.platform_name == "telegram"


class TestMessages:
    """Sending text, with and without keyboards."""

    def test_send_message(self, connector) -> None:
        rec = Recorder()
        with patch("requests.post", rec.post):
            result = connector.send_message("42", "سلام")
        assert result == {"message_id": 11}
        assert rec.methods == ["sendMessage"]
        assert rec.calls[0][2]["chat_id"] == "42"
        assert rec.calls[0][2]["text"] == "سلام"

    def test_send_message_with_id(self, connector) -> None:
        rec = Recorder({"message_id": 99})
        with patch("requests.post", rec.post):
            assert connector.send_message_with_id("1", "hi") == "99"

    def test_send_message_with_markup(self, connector) -> None:
        rec = Recorder()
        markup = {"inline_keyboard": [[{"text": "a", "callback_data": "b"}]]}
        with patch("requests.post", rec.post):
            connector.send_message_with_markup("1", "hi", markup)
        assert rec.calls[0][2]["reply_markup"] == markup

    def test_send_with_markup_alias(self, connector) -> None:
        rec = Recorder()
        with patch("requests.post", rec.post):
            connector.send_with_markup("1", "hi", {"inline_keyboard": []})
        assert rec.methods == ["sendMessage"]

    def test_send_message_with_keyboard(self, connector) -> None:
        rec = Recorder()
        with patch("requests.post", rec.post):
            connector.send_message_with_keyboard("1", "منو", [["آمار", "کاربران"]])
        markup = rec.calls[0][2]["reply_markup"]
        assert markup["keyboard"] == [[{"text": "آمار"}, {"text": "کاربران"}]]
        assert markup["resize_keyboard"] is True

    @pytest.mark.parametrize(
        ("labels", "styles"),
        [
            (
                ["🏠 منوی اصلی", "راهنما", "✅ تایید", "❌ لغو"],
                ["primary", None, "success", "danger"],
            ),
            (
                ["Main menu", "Help", "Approve", "Reject"],
                ["primary", None, "success", "danger"],
            ),
        ],
    )
    def test_reply_keyboard_styles_are_telegram_only(self, connector, labels, styles) -> None:
        rec = Recorder()
        with patch("requests.post", rec.post):
            connector.send_message_with_keyboard("1", "menu", [labels[:2], labels[2:]])

        rows = rec.calls[0][2]["reply_markup"]["keyboard"]
        assert [[button["text"] for button in row] for row in rows] == [labels[:2], labels[2:]]
        assert [[button.get("style") for button in row] for row in rows] == [styles[:2], styles[2:]]

    def test_send_inline_keyboard_flat(self, connector) -> None:
        rec = Recorder()
        with patch("requests.post", rec.post):
            connector.send_inline_keyboard("1", "hi", [("تایید", "ok:1"), ("رد", "no:1")])
        buttons = rec.calls[0][2]["reply_markup"]["inline_keyboard"][0]
        assert buttons[0] == {"text": "تایید", "callback_data": "ok:1", "style": "success"}
        assert buttons[1] == {"text": "رد", "callback_data": "no:1", "style": "danger"}

    def test_send_inline_keyboard_rows(self, connector) -> None:
        rec = Recorder()
        with patch("requests.post", rec.post):
            connector.send_inline_keyboard("1", "hi", [[("a", "1")], [("b", "2")]])
        rows = rec.calls[0][2]["reply_markup"]["inline_keyboard"]
        assert len(rows) == 2

    def test_inline_keyboard_styles_preserve_layout_callbacks_and_urls(self, connector) -> None:
        rec = Recorder()
        markup = {
            "inline_keyboard": [
                [
                    {"text": "Purchase", "callback_data": "plan:buy:pro"},
                    {"text": "Help", "url": "https://example.test/help"},
                ],
                [{"text": "Reject", "callback_data": "payment:reject:4"}],
                [{"text": "Main menu", "callback_data": "nav:home"}],
            ]
        }
        with patch("requests.post", rec.post):
            connector.send_message_with_markup("1", "choose", markup)

        sent = rec.calls[0][2]["reply_markup"]["inline_keyboard"]
        assert [[button["text"] for button in row] for row in sent] == [
            ["Purchase", "Help"],
            ["Reject"],
            ["Main menu"],
        ]
        assert sent[0][0] == {
            "text": "Purchase",
            "callback_data": "plan:buy:pro",
            "style": "primary",
        }
        assert sent[0][1] == {"text": "Help", "url": "https://example.test/help"}
        assert sent[1][0] == {
            "text": "Reject",
            "callback_data": "payment:reject:4",
            "style": "danger",
        }
        assert sent[2][0] == {
            "text": "Main menu",
            "callback_data": "nav:home",
            "style": "primary",
        }
        assert "style" not in markup["inline_keyboard"][0][0]

    def test_send_webapp_button(self, connector) -> None:
        rec = Recorder()
        with patch("requests.post", rec.post):
            connector.send_webapp_button("1", "hi", "باز کن", "https://app.example")
        button = rec.calls[0][2]["reply_markup"]["inline_keyboard"][0][0]
        assert button["web_app"] == {"url": "https://app.example"}

    def test_bale_payload_strips_telegram_button_styles(self, monkeypatch) -> None:
        from apps.platforms.bale import BaleConnector

        monkeypatch.setenv("BALE_BOT_TOKEN", "456:TEST")
        connector = BaleConnector()
        rec = Recorder()
        markup = {
            "inline_keyboard": [[{"text": "تایید", "callback_data": "ok:1", "style": "success"}]]
        }
        with patch("requests.post", rec.post):
            connector._send_with_markup("1", "hi", markup)
            connector.edit_message_text("1", 55, "edited", markup)
            connector.edit_message_reply_markup("1", 55, markup)

        for _, _, body in rec.calls:
            button = body["reply_markup"]["inline_keyboard"][0][0]
            assert button == {"text": "تایید", "callback_data": "ok:1"}
        assert markup["inline_keyboard"][0][0]["style"] == "success"


class TestEditing:
    """In-place editing powers the progress bar and submenu navigation."""

    def test_edit_message_text(self, connector) -> None:
        rec = Recorder()
        with patch("requests.post", rec.post):
            connector.edit_message_text("1", 55, "در حال پردازش")
        body = rec.calls[0][2]
        assert rec.methods == ["editMessageText"]
        assert body["message_id"] == 55
        assert body["text"] == "در حال پردازش"
        assert "reply_markup" not in body

    def test_edit_message_text_with_markup(self, connector) -> None:
        rec = Recorder()
        markup = {"inline_keyboard": []}
        with patch("requests.post", rec.post):
            connector.edit_message_text("1", 55, "t", markup)
        assert rec.calls[0][2]["reply_markup"] == markup

    def test_edit_message_reply_markup(self, connector) -> None:
        rec = Recorder()
        markup = {"inline_keyboard": [[{"text": "a", "callback_data": "b"}]]}
        with patch("requests.post", rec.post):
            connector.edit_message_reply_markup("1", 55, markup)
        assert rec.methods == ["editMessageReplyMarkup"]
        assert rec.calls[0][2]["reply_markup"] == markup

    def test_edit_message_markup_applies_telegram_style(self, connector) -> None:
        rec = Recorder()
        markup = {"inline_keyboard": [[{"text": "Approve", "callback_data": "pay:approve:2"}]]}
        with patch("requests.post", rec.post):
            connector.edit_message_reply_markup("1", 55, markup)
        assert rec.calls[0][2]["reply_markup"]["inline_keyboard"][0][0]["style"] == "success"
        assert "style" not in markup["inline_keyboard"][0][0]

    def test_answer_callback_query(self, connector) -> None:
        rec = Recorder(result=True)
        with patch("requests.post", rec.post):
            connector.answer_callback_query("cb1", "ثبت شد")
        body = rec.calls[0][2]
        assert rec.methods == ["answerCallbackQuery"]
        assert body["callback_query_id"] == "cb1"
        assert body["text"] == "ثبت شد"


class TestFiles:
    """Upload and download of receipts and tool output."""

    def test_download_file(self, connector) -> None:
        """getFile and the actual download are two different calls."""
        seen: list[str] = []

        def fake_get(url, **kwargs):
            seen.append(url)
            r = MagicMock()
            if url.endswith("/getFile"):
                r.json.return_value = {"ok": True, "result": {"file_path": "docs/a.pdf"}}
            else:
                r.content = b"PDF-BYTES"
                r.headers = {"Content-Type": "application/pdf"}
            return r

        with patch("requests.get", fake_get):
            pf = connector.download_file("FILEID")
        assert pf.content == b"PDF-BYTES"
        assert "a.pdf" in pf.filename
        assert seen[0].endswith("getFile")
        assert seen[1].endswith("/file/bot123:TEST/docs/a.pdf")

    def test_download_file_without_path_raises(self, connector) -> None:
        rec = Recorder(result={})
        with patch("requests.get", rec.get):
            with pytest.raises(PlatformConnectorError):
                connector.download_file("FILEID")

    def test_download_file_enforces_streaming_size_ceiling(self, connector) -> None:
        response = MagicMock()
        response.headers = {"Content-Length": "6"}
        response.iter_content.return_value = [b"1234", b"56"]
        response.raise_for_status.return_value = None
        with (
            patch.object(connector, "_get", return_value={"file_path": "docs/a.pdf"}),
            patch("requests.get", return_value=response),
        ):
            with pytest.raises(PlatformConnectorError):
                connector.download_file("FILEID", max_bytes=5)

    def test_send_document(self, connector) -> None:
        rec = Recorder()
        with patch("requests.post", rec.post):
            connector.send_document("1", b"data", "caption", "out.pdf")
        assert rec.methods == ["sendDocument"]
        assert rec.calls[0][2]["chat_id"] == "1"
        assert rec.calls[0][2]["caption"] == "caption"

    def test_send_photo(self, connector) -> None:
        rec = Recorder()
        with patch("requests.post", rec.post):
            connector.send_photo("1", b"img", "رسید")
        assert rec.methods == ["sendPhoto"]
        assert rec.calls[0][2]["chat_id"] == "1"

    def test_upload_file_uses_send_document(self, connector) -> None:
        from apps.platforms.base import PlatformFile

        rec = Recorder()
        with patch("requests.post", rec.post):
            connector.upload_file(
                PlatformFile(content=b"x", filename="r.pdf", mime_type="application/pdf"),
                "1",
                "c",
            )
        assert rec.methods == ["sendDocument"]


class TestWebhook:
    """Webhook lifecycle."""

    def test_set_webhook(self, connector) -> None:
        rec = Recorder(result=True)
        with patch("requests.post", rec.post):
            assert connector.set_webhook("https://x/api/", "s3cret") is True
        body = rec.calls[0][2]
        assert body["url"] == "https://x/api/"
        assert body["secret_token"] == "s3cret"

    def test_set_webhook_without_secret(self, connector) -> None:
        rec = Recorder(result=True)
        with patch("requests.post", rec.post):
            connector.set_webhook("https://x/api/")
        assert "secret_token" not in rec.calls[0][2]

    def test_get_webhook_info(self, connector) -> None:
        rec = Recorder(result={"url": "https://x/", "pending_update_count": 0})
        with patch("requests.get", rec.get):
            info = connector.get_webhook_info()
        assert rec.methods == ["getWebhookInfo"]
        assert info["pending_update_count"] == 0

    def test_delete_webhook(self, connector) -> None:
        rec = Recorder(result=True)
        with patch("requests.post", rec.post):
            assert connector.delete_webhook(drop_pending_updates=True) is True
        assert rec.calls[0][2]["drop_pending_updates"] is True

    def test_get_updates(self, connector) -> None:
        rec = Recorder(result=[{"update_id": 1}])
        with patch("requests.get", rec.get):
            updates = connector.get_updates(offset=5)
        assert updates == [{"update_id": 1}]
        assert rec.calls[0][2]["offset"] == 5

    def test_get_updates_without_offset(self, connector) -> None:
        rec = Recorder(result=[])
        with patch("requests.get", rec.get):
            assert connector.get_updates() == []
        assert "offset" not in rec.calls[0][2]


class TestErrorHandling:
    """A failing API call must surface as a clear error."""

    def test_api_error_raises(self, connector) -> None:
        bad = MagicMock()
        bad.json.return_value = {"ok": False, "description": "Bad Request: chat not found"}
        with patch("requests.post", lambda *a, **k: bad):
            with pytest.raises(PlatformConnectorError):
                connector.send_message("1", "hi")

    def test_non_dict_result_is_normalised(self, connector) -> None:
        r = MagicMock()
        r.json.return_value = {"ok": True, "result": True}
        with patch("requests.post", lambda *a, **k: r):
            assert connector.send_message("1", "hi") == {}


class TestReplyKeyboard:
    """Hard buttons must actually stay on screen (the Bale-compatible menu)."""

    @staticmethod
    def _markup(connector: TelegramConnector, **kwargs) -> dict:
        """Return the reply_markup that would be sent."""
        rec = Recorder()
        with patch("requests.post", rec.post):
            connector.send_message_with_keyboard("1", "منو", [["آمار", "کاربران"]], **kwargs)
        return rec.calls[0][2]["reply_markup"]

    def test_uses_reply_keyboard_not_inline(self, connector) -> None:
        """A reply keyboard must not be serialised as an inline one."""
        markup = self._markup(connector)
        assert "keyboard" in markup
        assert "inline_keyboard" not in markup

    def test_is_persistent_is_set(self, connector) -> None:
        """Without this Telegram hides the keyboard on the first message."""
        assert self._markup(connector)["is_persistent"] is True

    def test_rows_and_labels_preserved(self, connector) -> None:
        kb = [["آمار", "کاربران"], ["اشتراک", "کیف پول"]]
        rec = Recorder()
        with patch("requests.post", rec.post):
            connector.send_message_with_keyboard("1", "منو", kb)
        rows = rec.calls[0][2]["reply_markup"]["keyboard"]
        assert [[button["text"] for button in row] for row in rows] == kb

    def test_resize_and_one_time_flags(self, connector) -> None:
        markup = self._markup(connector)
        assert markup["resize_keyboard"] is True
        assert markup["one_time_keyboard"] is False

    def test_selective_and_placeholder_optional(self, connector) -> None:
        plain = self._markup(connector)
        assert "selective" not in plain
        assert "input_field_placeholder" not in plain
        rich = self._markup(connector, selective=True, placeholder="پیام…")
        assert rich["selective"] is True
        assert rich["input_field_placeholder"] == "پیام…"

    def test_remove_keyboard(self, connector) -> None:
        rec = Recorder()
        with patch("requests.post", rec.post):
            connector.remove_keyboard("1")
        assert rec.calls[0][2]["reply_markup"] == {"remove_keyboard": True}


class TestParseModeAndEscaping:
    """Our copy contains <b> tags, so Telegram must be told to parse HTML."""

    def test_send_message_includes_parse_mode(self, connector) -> None:
        rec = Recorder()
        with patch("requests.post", rec.post):
            connector.send_message("1", "سلام <b>دنیا</b>")
        assert rec.calls[0][2]["parse_mode"] == "HTML"

    def test_parse_mode_on_markup_messages(self, connector) -> None:
        rec = Recorder()
        with patch("requests.post", rec.post):
            connector.send_message_with_markup("1", "t", {"inline_keyboard": []})
        assert rec.calls[0][2]["parse_mode"] == "HTML"

    def test_parse_mode_on_edit(self, connector) -> None:
        rec = Recorder()
        with patch("requests.post", rec.post):
            connector.edit_message_text("1", 5, "در حال پردازش")
        assert rec.calls[0][2]["parse_mode"] == "HTML"

    def test_markup_is_not_double_escaped(self, connector) -> None:
        """Our own tags must reach Telegram verbatim, not as &lt;b&gt;."""
        rec = Recorder()
        with patch("requests.post", rec.post):
            connector.send_message("1", "<b>کیف پول</b>")
        assert rec.calls[0][2]["text"] == "<b>کیف پول</b>"

    def test_escape_html(self) -> None:
        from apps.platforms.telegram import escape_html

        assert escape_html("a & b") == "a &amp; b"
        assert escape_html("<script>") == "&lt;script&gt;"
        assert escape_html("پلن &lt;ب&gt;") == "پلن &amp;lt;ب&amp;gt;"

    @staticmethod
    def _raw(body: dict) -> MagicMock:
        """A response object returning a raw Telegram body (not wrapped)."""
        response = MagicMock()
        response.json.return_value = body
        return response

    def test_api_rejection_is_surfaced(self, connector) -> None:
        """A rejected payload must raise, not vanish silently."""
        from apps.platforms.base import PlatformConnectorError

        error = self._raw({"ok": False, "description": "Bad Request: can't parse entities"})
        with patch("requests.post", return_value=error):
            with pytest.raises(PlatformConnectorError) as exc:
                connector.send_message("1", "<broken")
        assert "can't parse entities" in str(exc.value)

    def test_get_rejection_is_surfaced(self, connector) -> None:
        from apps.platforms.base import PlatformConnectorError

        error = self._raw({"ok": False, "description": "Unauthorized"})
        with patch("requests.get", return_value=error):
            with pytest.raises(PlatformConnectorError) as exc:
                connector.get_webhook_info()
        assert "Unauthorized" in str(exc.value)


# --- registry + error-body regressions -----------------------------------


class TestRegistryRegistration:
    """Telegram must be reachable through the registry, not only by import."""

    def test_get_connector_returns_telegram_connector(self):
        """get_connector('telegram') returns a TelegramConnector.

        Regression: Telegram was gated behind TELEGRAM_RUBIKA, so on a default
        deployment the registry raised "Unsupported platform 'telegram'".
        """
        from apps.platforms.registry import get_connector
        from apps.platforms.telegram import TelegramConnector

        assert isinstance(get_connector("telegram"), TelegramConnector)

    def test_registry_gates_on_the_telegram_flag(self, monkeypatch):
        """With TELEGRAM off, telegram is refused rather than silently served."""
        import apps.platforms.registry as registry
        from apps.platforms.base import PlatformConnectorError

        monkeypatch.setitem(registry.FEATURE_FLAGS, "TELEGRAM", False)
        with pytest.raises(PlatformConnectorError, match="Unsupported platform"):
            registry.get_connector("telegram")


class TestErrorBodySurfaced:
    """A 4xx from Telegram must carry Telegram's own explanation."""

    def _response(self, status, text, json_body=None):
        resp = requests.Response()
        resp.status_code = status
        resp._content = text.encode()
        resp.url = "https://api.telegram.org/botX/sendMessage"
        if json_body is not None:
            resp.headers["Content-Type"] = "application/json"
        return resp

    def test_post_raises_with_telegram_description(self, connector):
        """The description from the JSON body reaches the exception message."""
        payload = json.dumps(
            {"ok": False, "error_code": 400, "description": "chat not found"}
        ).encode()

        def fake_post(*a, **kw):
            r = self._response(400, payload.decode(), json_body=True)
            return r

        with patch("apps.platforms.telegram.requests.post", side_effect=fake_post):
            with pytest.raises(PlatformConnectorError) as exc:
                connector.send_message("123", "hi")

        message = str(exc.value)
        assert "chat not found" in message
        assert "400" in message
        # The payload we sent is included, so the cause is diagnosable.
        assert "chat_id=123" in message

    def test_post_raises_with_non_json_body(self, connector):
        """A non-JSON error body is still reported instead of being lost."""
        with patch("apps.platforms.telegram.requests.post") as mock:
            mock.return_value = self._response(502, "<html>bad gateway</html>")
            with pytest.raises(PlatformConnectorError) as exc:
                connector.send_message("123", "hi")
        assert "bad gateway" in str(exc.value)
        assert "502" in str(exc.value)

    def test_token_never_appears_in_the_error(self, connector):
        """The bot token must not leak into logs via the request summary."""
        with patch("apps.platforms.telegram.requests.post") as mock:
            mock.return_value = self._response(400, '{"ok":false,"description":"nope"}')
            with pytest.raises(PlatformConnectorError) as exc:
                connector.send_message("123", "hi")
        assert connector.bot_token not in str(exc.value)


class TestStartWebhookSends:
    """A /start update must actually reach sendMessage."""

    def test_start_update_produces_send_message(self, monkeypatch):
        """Posting a /start update calls sendMessage for that user.

        This is the end-to-end shape of the production failure: the webhook
        accepted the update, so the fault was downstream in the connector.
        """
        import json

        from django.test import Client

        from apps.bridge import nav

        sent = []

        class FakeConnector:
            def send_message(self, chat_id, text, *a, **kw):
                sent.append((str(chat_id), text))
                return {"message_id": 1}

            def send_message_with_markup(self, chat_id, text, markup, *a, **kw):
                sent.append((str(chat_id), text))
                return {"message_id": 1}

            def __getattr__(self, name):
                return lambda *a, **kw: {}

        monkeypatch.setenv("ACTIVE_PLATFORM", "telegram")
        monkeypatch.setattr(nav, "_connector", lambda platform: FakeConnector())

        update = {
            "update_id": 1,
            "message": {
                "message_id": 1,
                "from": {"id": 1008962574, "first_name": "amir"},
                "chat": {"id": 1008962574, "type": "private"},
                "date": 1700000000,
                "text": "/start",
            },
        }
        response = Client().post(
            "/api/v1/bridge/webhooks/telegram/",
            data=json.dumps(update),
            content_type="application/json",
        )
        assert response.status_code == 200
        assert sent, "the webhook accepted the update but never sent a reply"
        assert sent[0][0] == "1008962574"
