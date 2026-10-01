"""Telegram-specific file behaviour: download, upload, progress, limits."""

from unittest.mock import MagicMock, patch

import pytest

# Bound at import time: the `box` fixture patches the connector class, so a
# late import would resolve to the mock instead of the real class.
from apps.platforms.telegram import TelegramConnector as _RealConnector

pytestmark = pytest.mark.django_db


class Box:
    """Connector stub exposing every method the file layer uses."""

    def __init__(self) -> None:
        self.messages: list[str] = []
        self.edits: list[str] = []
        self.uploads: list[tuple[str, int]] = []
        self.keyboards: list[list[list[str]]] = []

    def send_message(self, chat_id, text):
        self.messages.append(text)
        return {"message_id": 1}

    def send_message_with_id(self, chat_id, text):
        self.messages.append(text)
        return "1"

    def send_message_with_markup(self, chat_id, text, markup):
        self.messages.append(text)
        return {"message_id": 1}

    send_with_markup = send_message_with_markup

    def send_message_with_keyboard(self, chat_id, text, keyboard):
        self.messages.append(text)
        self.keyboards.append(keyboard)
        return {"message_id": 1}

    def edit_message_text(self, chat_id, message_id, text, markup=None):
        self.edits.append(text)
        return {"message_id": message_id}

    def answer_callback_query(self, callback_query_id, text=""):
        return {"ok": True}

    def download_file(self, file_ref):
        from apps.platforms.base import PlatformFile

        return PlatformFile(content="متن نمونه".encode(), filename="a.txt", mime_type="text/plain")

    def upload_file(self, file, target_chat_ref, caption=""):
        self.uploads.append((file.filename, len(file.content)))
        return {"message_id": 1}

    def send_photo(self, chat_id, data, caption=""):
        self.uploads.append(("photo", len(data)))
        return {"message_id": 1}


@pytest.fixture
def box(monkeypatch):
    """Stub the connector and pin Telegram as the active platform."""
    from unittest.mock import patch as _patch

    monkeypatch.setenv("ACTIVE_PLATFORM", "telegram")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:TEST")
    out = Box()
    with _patch("apps.platforms.registry.get_connector", return_value=out):
        with _patch("apps.platforms.telegram.TelegramConnector", return_value=out):
            from apps.bridge import commands as bridge_commands

            bridge_commands._COMMAND_HANDLERS.clear()
            yield out
            bridge_commands._COMMAND_HANDLERS.clear()


def _bare_connector():
    """A Telegram connector with just the attributes the tests need."""
    conn = _RealConnector.__new__(_RealConnector)
    conn.timeout_seconds = 5
    conn.bot_api_url = "https://api.telegram.org/bot1"
    conn.file_api_url = "https://api.telegram.org/file/bot1"
    return conn


def handler(box):
    """A Telegram handler bound to the stub."""
    from apps.bridge.commands import TelegramCommandHandler

    h = TelegramCommandHandler.__new__(TelegramCommandHandler)
    h.platform_name = "telegram"
    h.connector = box
    return h


def _post(update: dict):
    """POST an update to the Telegram webhook (no secret header in tests)."""
    import json

    from django.test import Client

    return Client().post(
        "/api/v1/bridge/webhooks/telegram/",
        data=json.dumps(update),
        content_type="application/json",
    )


def _message(message_id: int, chat_id: int, **fields) -> dict:
    """Build a Telegram message update for ``chat_id``."""
    return {
        "update_id": message_id,
        "message": {
            "message_id": message_id,
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": chat_id},
            **fields,
        },
    }


class TestDownloadAndUpload:
    """Telegram's getFile/sendDocument path."""

    def test_download_uses_getfile(self) -> None:
        from apps.platforms.telegram import TelegramConnector

        conn = TelegramConnector.__new__(TelegramConnector)
        conn.timeout_seconds = 5
        conn.bot_api_url = "https://api.telegram.org/bot1"
        conn.file_api_url = "https://api.telegram.org/file/bot1"
        with patch.object(conn, "_get", return_value={"file_path": "docs/a.pdf"}) as get:
            with patch("requests.get") as http:
                http.return_value.content = b"DATA"
                http.return_value.headers = {"Content-Type": "application/pdf"}
                out = conn.download_file("FILEID")
        assert get.call_args.args[0] == "getFile"
        assert get.call_args.args[1] == {"file_id": "FILEID"}
        assert out.content == b"DATA"

    def test_upload_goes_through_senddocument(self) -> None:
        from apps.platforms.base import PlatformFile
        from apps.platforms.telegram import TelegramConnector

        conn = TelegramConnector.__new__(TelegramConnector)
        conn.timeout_seconds = 5
        conn.bot_api_url = "https://api.telegram.org/bot1"
        with patch("requests.post") as post:
            post.return_value.json.return_value = {"ok": True, "result": {"message_id": 3}}
            conn.upload_file(
                PlatformFile(content=b"x", filename="r.pdf", mime_type="application/pdf"),
                "42",
                "caption",
            )
        assert post.call_args.args[0].endswith("/sendDocument")
        assert post.call_args.kwargs["data"]["chat_id"] == "42"


class TestProgressOnTelegram:
    """The live progress bar uses editMessageText."""

    def test_progress_updates_the_same_message(self, box) -> None:
        from apps.files.commands import PendingActionStore, handle_document

        h = handler(box)
        h.handle_command("1", "2", "/extract")
        with patch(
            "apps.files.commands._download",
            return_value=("متن".encode(), "a.txt", "text/plain"),
        ):
            handle_document(h, "1", "2", {"file_id": "f1"})
        assert any(m.startswith("⏳") for m in box.messages)
        assert box.edits, "no in-place update happened"
        assert "✅" in box.edits[-1]
        PendingActionStore._store.clear()

    def test_error_is_never_lost(self, box) -> None:
        """If editing fails, the error still reaches the user."""
        from apps.files.commands import PendingActionStore, handle_document
        from apps.files.services import FileToolError

        h = handler(box)
        h.handle_command("1", "2", "/extract")
        with patch("apps.files.commands._download", side_effect=FileToolError("قطعی شبکه")):
            handle_document(h, "1", "2", {"file_id": "f1"})
        assert any("قطعی شبکه" in m for m in box.messages + box.edits)
        PendingActionStore._store.clear()


class TestSizeLimit:
    """Telegram's own 20MB download limit is enforced by the app too."""

    def test_limit_is_20mb(self) -> None:
        from apps.files.services import MAX_FILE_SIZE

        assert MAX_FILE_SIZE == 20 * 1024 * 1024

    def test_oversized_declared_size_refused(self, box) -> None:
        from apps.files.commands import handle_document

        h = handler(box)
        with patch("apps.files.commands._download") as dl:
            assert (
                handle_document(h, "1", "2", {"file_id": "x", "file_size": 50 * 1024 * 1024})
                is True
            )
        assert not dl.called, "an oversized file was downloaded"
        assert any("بیش از حد مجاز" in m for m in box.messages)


class TestInlineKeyboards:
    """Glass buttons render identically on Telegram."""

    def test_inline_buttons(self, box) -> None:

        conn = _bare_connector()
        send = MagicMock()
        conn._send_with_markup = send
        conn.send_inline_keyboard("1", "hi", [("تایید", "appr:ok:1"), ("رد", "appr:no:1")])
        row = send.call_args.args[2]["inline_keyboard"][0]
        assert row[0] == {"text": "تایید", "callback_data": "appr:ok:1"}

    def test_reply_keyboard_keeps_layout(self, box) -> None:

        conn = _bare_connector()
        send = MagicMock()
        conn._send_with_markup = send
        conn.send_message_with_keyboard("1", "منو", [["آمار", "کاربران"], ["تنظیمات"]])
        markup = send.call_args.args[2]
        assert markup["keyboard"] == [["آمار", "کاربران"], ["تنظیمات"]]
        assert markup["resize_keyboard"] is True

    def test_nav_button_presses_edit_in_place(self, box) -> None:
        """Glass navigation works over the Telegram webhook."""
        import json

        from django.test import Client

        h = handler(box)
        h.handle_command("1", "1000", "/start")
        box.edits.clear()
        response = Client().post(
            "/api/v1/bridge/webhooks/telegram/",
            data=json.dumps(
                {
                    "update_id": 1,
                    "callback_query": {
                        "id": "cb",
                        "from": {"id": 1000},
                        "data": "nav:wallet",
                        "message": {"chat": {"id": 1000}, "message_id": 5},
                    },
                }
            ),
            content_type="application/json",
        )
        assert response.status_code == 200
        assert box.edits and "کیف پول" in box.edits[0]


class TestWebhookFileTriggers:
    """The file menu must work when its labels arrive as plain text."""

    def test_menu_label_text_arms_the_tool(self, box) -> None:
        """A reply-keyboard label is text, not a command — it must still arm."""
        from apps.files.commands import PendingActionStore

        response = _post(_message(1, 1000, text="📄 استخراج متن"))
        assert response.status_code == 200
        assert response.json()["command_handled"] is True
        pending = PendingActionStore.get("telegram", "1000")
        assert pending is not None and pending[0] == "extract"
        assert any("فایل مورد نظر" in m for m in box.messages)
        PendingActionStore._store.clear()

    def test_labeled_file_is_processed_right_away(self, box) -> None:
        """A file whose caption picks a tool is processed in the same message."""
        from apps.files.commands import PendingActionStore

        response = _post(
            _message(
                2,
                1001,
                document={
                    "file_id": "abc",
                    "file_name": "a.txt",
                    "mime_type": "text/plain",
                    "file_size": 11,
                },
                caption="📄 استخراج متن",
            )
        )
        assert response.status_code == 200
        assert response.json()["event"] == "document"
        assert any("استخراج شد" in m for m in box.messages)
        # The tool consumed the upload instead of leaving it armed.
        assert PendingActionStore.get("telegram", "1001") is None

    def test_photo_list_reaches_the_pending_tool(self, box) -> None:
        """Telegram sends a photo as a LIST of sizes — it must not be dropped."""
        from apps.files.commands import PendingActionStore

        PendingActionStore.set("telegram", "1002", "extract")
        photo = [
            {"file_id": "p1", "file_unique_id": "u1", "width": 10, "height": 10, "file_size": 5}
        ]
        response = _post(_message(3, 1002, photo=photo))
        assert response.status_code == 200
        assert response.json()["event"] == "document"
        assert any("استخراج شد" in m for m in box.messages)
        PendingActionStore._store.clear()

    def test_non_tool_caption_falls_back_to_the_command(self, box) -> None:
        """Media-first dispatch must not swallow a real command caption."""
        response = _post(
            _message(
                4,
                1003,
                document={"file_id": "abc", "file_name": "a.txt", "mime_type": "text/plain"},
                caption="/about",
            )
        )
        assert response.status_code == 200
        assert response.json()["command_handled"] is True
        assert any("درباره" in m for m in box.messages)
