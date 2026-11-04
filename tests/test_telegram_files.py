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
        #: Keyboard of each sent message (same order as ``messages``).
        self.markups: list[dict | None] = []
        #: Keyboard of each in-place edit (same order as ``edits``).
        self.edit_markups: list[dict | None] = []
        #: Ids of the messages the bot deleted (a retired progress line).
        self.deletes: list[str] = []
        #: Keyboard-only edits (a pressed button being stripped).
        self.markup_edits: list[dict] = []
        #: ``(chat id, text)`` of every send — the support flow answers
        #: *different* people (user and admin), so the chat is part of it.
        self.sent: list[tuple[str, str]] = []

    def keyboard_after(self, needle: str) -> dict | None:
        """Inline keyboard attached to the message/edit carrying ``needle``.

        Args:
            needle: Substring of the message body.

        Returns:
            The markup, or ``None`` when that message has no glass keyboard.
        """
        for text, markup in zip(self.edits, self.edit_markups, strict=False):
            if needle in text and markup and markup.get("inline_keyboard"):
                return markup
        for text, markup in zip(self.messages, self.markups, strict=False):
            if needle in text and markup and markup.get("inline_keyboard"):
                return markup
        return None

    def reset(self) -> None:
        """Forget every recorded message, edit and keyboard."""
        self.messages.clear()
        self.edits.clear()
        self.markups.clear()
        self.edit_markups.clear()
        self.deletes.clear()
        self.markup_edits.clear()
        self.sent.clear()

    def delete_message(self, chat_id, message_id):
        """Record the deletion (the message itself stays in the log)."""
        self.deletes.append(str(message_id))
        return {"ok": True}

    def edit_message_reply_markup(self, chat_id, message_id, markup):
        """Record a keyboard-only edit (buttons stripped after a press)."""
        self.markup_edits.append(markup)
        return {"message_id": message_id}

    def send_message(self, chat_id, text):
        self.messages.append(text)
        self.markups.append(None)
        self.sent.append((str(chat_id), text))
        return {"message_id": 1}

    def send_message_with_id(self, chat_id, text):
        self.messages.append(text)
        self.markups.append(None)
        self.sent.append((str(chat_id), text))
        return "1"

    def send_message_with_markup(self, chat_id, text, markup):
        self.messages.append(text)
        self.markups.append(markup)
        self.sent.append((str(chat_id), text))
        return {"message_id": 1}

    send_with_markup = send_message_with_markup

    def send_message_with_keyboard(self, chat_id, text, keyboard):
        self.messages.append(text)
        self.markups.append(None)
        self.keyboards.append(keyboard)
        self.sent.append((str(chat_id), text))
        return {"message_id": 1}

    def edit_message_text(self, chat_id, message_id, text, markup=None):
        self.edits.append(text)
        self.edit_markups.append(markup)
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
        # /extract always ships a .txt now (Persian RTL text must not be
        # truncated in a chat message), so the status line is retired and the
        # completion arrives as the closing message rather than an edit.
        assert "✅" in box.messages[-1] or any("✅" in m for m in box.messages)
        PendingActionStore.clear("telegram", "1")

    def test_error_is_never_lost(self, box) -> None:
        """If editing fails, the error still reaches the user."""
        from apps.files.commands import PendingActionStore, handle_document
        from apps.files.services import FileToolError

        h = handler(box)
        h.handle_command("1", "2", "/extract")
        with patch("apps.files.commands._download", side_effect=FileToolError("قطعی شبکه")):
            handle_document(h, "1", "2", {"file_id": "f1"})
        assert any("قطعی شبکه" in m for m in box.messages + box.edits)
        PendingActionStore.clear("telegram", "1")


class TestSizeLimit:
    """Basic upload ceiling (10 MiB) is enforced before download."""

    def test_limit_is_100_mib(self) -> None:
        from apps.files.services import MAX_FILE_SIZE

        assert MAX_FILE_SIZE == 10 * 1024 * 1024

    def test_oversized_declared_size_refused(self, box) -> None:
        from apps.files.commands import handle_document

        h = handler(box)
        with patch("apps.files.commands._download") as dl:
            assert (
                handle_document(h, "1", "2", {"file_id": "x", "file_size": 200 * 1024 * 1024})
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
        assert markup["keyboard"] == [
            [{"text": "آمار"}, {"text": "کاربران"}],
            [{"text": "تنظیمات"}],
        ]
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
        assert pending is not None and pending.action == "extract"
        assert any("فایل PDF/DOCX/TXT" in m for m in box.messages)
        PendingActionStore.clear("telegram", "1")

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
        assert _said(box, "استخراج شد")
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
        assert _said(box, "استخراج شد")
        PendingActionStore.clear("telegram", "1")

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


def _doc_update(
    message_id: int,
    chat_id: int,
    file_id: str = "abc",
    name: str = "a.txt",
    size: int = 11,
) -> dict:
    """A plain upload with no caption — no tool is chosen by it."""
    return _message(
        message_id,
        chat_id,
        document={
            "file_id": file_id,
            "file_name": name,
            "mime_type": "text/plain",
            "file_size": size,
        },
    )


def _callback_update(data: str, chat_id: int, message_id: int = 77) -> dict:
    """A pressed inline button."""
    return {
        "update_id": message_id,
        "callback_query": {
            "id": f"cb{message_id}",
            "from": {"id": chat_id},
            "data": data,
            "message": {"message_id": message_id, "chat": {"id": chat_id, "type": "private"}},
        },
    }


def _buttons(markup: dict) -> list[tuple[str, str]]:
    """Flatten an ``InlineKeyboardMarkup`` into ``(label, callback_data)``."""
    return [
        (str(button.get("text", "")), str(button.get("callback_data", "")))
        for row in markup.get("inline_keyboard", [])
        for button in row
    ]


RECEIPT_LINE = "یک ابزار انتخاب کن"
PROMPT_LINE = "فایل PDF/DOCX/TXT"
DONE_LINE = "✅ انجام شد در"


def _said(box, needle: str) -> bool:
    """Whether the bot said ``needle`` — sent, or edited into the answer.

    A text result turns the progress message into the reply instead of
    sending a new one, so a test that only looks at ``box.messages`` would
    miss half of what the user actually reads.
    """
    return any(needle in m for m in [*box.messages, *box.edits])


class TestFileFirstFlow:
    """A file that arrives before its tool is stored, offered and then used.

    This is the flow behind the reported bug: the user sends the file, is told
    it arrived — and every following way of naming a tool (glass button, menu
    label or ``/command``) must run on **that** file instead of asking again.
    """

    def teardown_method(self) -> None:
        from apps.files.commands import PendingActionStore

        PendingActionStore.clear_all()

    @staticmethod
    def _press(box, label: str) -> str:
        """Read the ``filetool:`` data of a button on the receipt message."""
        markup = box.keyboard_after(RECEIPT_LINE)
        assert markup is not None, "the file-received message has no tool keyboard"
        return dict(_buttons(markup))[label]

    def test_file_received_message_has_inline_keyboard(self, box) -> None:
        """TASK 2 — the receipt carries every tool for the file that arrived."""
        from apps.files.models import UploadedFile

        response = _post(_doc_update(1, 1100))
        assert response.status_code == 200
        assert response.json()["event"] == "document"

        receipt = next(m for m in box.edits if RECEIPT_LINE in m)
        assert "📥 فایل دریافت شد: a.txt" in receipt

        markup = box.keyboard_after(RECEIPT_LINE)
        assert markup is not None, "the receipt has no inline keyboard"
        assert [label for label, _ in _buttons(markup)] == [
            "📄 استخراج متن",
            "📊 شمارش کلمات",
            "🔄 تبدیل",
            "✂️ تقسیم",
            "🔗 ادغام",
            "🗜️ فشرده‌سازی",
            "🔍 OCR",
            "🔙 بازگشت",
            "🏠 منوی اصلی",
            "❌ بستن",
        ]
        for label, data in _buttons(markup):
            if label in {"🏠 منوی اصلی", "🔙 بازگشت"}:
                assert data.startswith("nav:")
                continue
            if label == "❌ بستن":
                assert data == "user:close"
                continue
            # Short database handle, never the (too long) platform file id.
            assert data.startswith("filetool:")
            assert data.split(":")[2].isdigit()
        assert UploadedFile.objects.filter(user_id="1100", action="").count() == 1

    def test_pending_state_persists_file_id(self, box) -> None:
        """TASK 5 — the store keeps the file, its metadata and where it came from."""
        from apps.files.commands import PendingActionStore

        _post(_doc_update(2, 1101, file_id="abc", name="report.pdf", size=2048))
        pending = PendingActionStore.get("telegram", "1101")
        assert pending is not None, "the received file was not remembered"
        assert pending.stage == PendingActionStore.STAGE_FILE
        assert pending.file_id == "abc"
        assert pending.file_name == "report.pdf"
        assert pending.mime_type == "text/plain"
        assert pending.size > 0, "no size was remembered for the stored file"
        assert pending.platform == "telegram"
        assert pending.chat_id == "1101"
        assert pending.message_id == "2"
        assert pending.handle.isdigit()

    def test_file_first_then_tool_processes(self, box) -> None:
        """TASK 1 Order A — the picker button runs the tool on that very file."""
        from apps.files.commands import PendingActionStore

        _post(_doc_update(3, 1102))
        press = self._press(box, "📄 استخراج متن")
        assert press.startswith("filetool:extract:")

        box.reset()
        response = _post(_callback_update(press, chat_id=1102))
        assert response.status_code == 200
        assert response.json()["event"] == "callback"
        assert _said(box, "استخراج شد"), "the stored file was not processed"
        assert not any(PROMPT_LINE in m for m in box.messages), "it asked for a file it already had"
        assert PendingActionStore.get("telegram", "1102") is None, "the file was left pending"

    def test_tool_first_then_file_processes(self, box) -> None:
        """TASK 1 Order B — a bare prompt, then the file runs the tool."""
        from apps.files.commands import PendingActionStore

        response = _post(_message(4, 1103, text="📄 استخراج متن"))
        assert response.status_code == 200
        assert response.json()["command_handled"] is True

        # TASK 1 — the prompt is deliberately bare: an inline row here would
        # go stale the moment the file arrives (the hard menu below stays).
        assert PROMPT_LINE in " ".join(box.messages)
        assert box.keyboard_after(PROMPT_LINE) is None, "the tool prompt has inline buttons"
        pending = PendingActionStore.get("telegram", "1103")
        assert pending is not None and pending.stage == PendingActionStore.STAGE_READY

        _post(_doc_update(5, 1103))
        assert _said(box, "استخراج شد"), "the upload was not processed"
        assert PendingActionStore.get("telegram", "1103") is None

    def test_extract_command_after_file_uses_stored_file(self, box) -> None:
        """TASK 6 — a command typed after the upload must not ask for it again."""
        _post(_doc_update(6, 1104))
        box.reset()

        response = _post(_message(7, 1104, text="/extract"))
        assert response.status_code == 200
        assert response.json()["command_handled"] is True
        assert _said(box, "استخراج شد"), "the stored file was not used"
        assert not any(
            PROMPT_LINE in m for m in box.messages
        ), "the bot asked for a file it already had"

    def test_result_message_has_after_result_keyboard(self, box) -> None:
        """TASK 4 — the finished run offers again / other tools / main menu."""
        _post(_doc_update(8, 1105))
        press = self._press(box, "📄 استخراج متن")
        _post(_callback_update(press, chat_id=1105))

        markup = box.keyboard_after(DONE_LINE)
        assert markup is not None, "the finished run offers no follow-up"
        pairs = _buttons(markup)
        assert [label for label, _ in pairs] == [
            "🔁 دوباره",
            "📚 ابزارهای دیگه",
            "🏠 منو",
            "❌ بستن",
        ]
        assert pairs[0][1].startswith("filetool:extract:"), "دوباره must re-run the same tool"
        assert pairs[1][1].startswith("filetool:tools:"), "ابزارهای دیگه must reopen the picker"
        assert pairs[2][1] == "nav:home"
        assert pairs[3][1] == "user:close", "the result screen must close like every panel"

    def test_other_tools_button_reopens_the_picker(self, box) -> None:
        """``📚 ابزارهای دیگه`` brings the tool picker back for the same file."""
        _post(_doc_update(9, 1106))
        press = self._press(box, "📄 استخراج متن")
        _post(_callback_update(press, chat_id=1106))
        done = box.keyboard_after(DONE_LINE)
        assert done is not None
        reopen = dict(_buttons(done))["📚 ابزارهای دیگه"]

        box.reset()
        response = _post(_callback_update(reopen, chat_id=1106, message_id=42))
        assert response.status_code == 200
        assert response.json()["event"] == "callback"
        picker = box.keyboard_after(RECEIPT_LINE)
        assert picker is not None, "the picker was not restored"
        assert "📄 استخراج متن" in [label for label, _ in _buttons(picker)]

    def test_plain_text_while_a_file_waits_offers_the_picker(self, box) -> None:
        """Chatting between the upload and the tool is answered, not swallowed."""
        _post(_doc_update(10, 1107))
        box.reset()

        response = _post(_message(11, 1107, text="سلام"))
        assert response.status_code == 200
        assert response.json()["command_handled"] is True
        assert box.keyboard_after(RECEIPT_LINE) is not None, "the picker was not offered again"


class TestCleanFileUX:
    """TASK 1/5 — no stale button survives a state change.

    Every transition removes the UI it replaces: pressing a tool strips the
    row that offered it, the prompt arrives bare, the finished run carries the
    follow-up row, ``🔁 دوباره`` re-arms the tool for the file that expired and
    ``📚 ابزارهای دیگه`` reopens the picker without adding a second message.
    """

    def teardown_method(self) -> None:
        from apps.files.commands import PendingActionStore

        PendingActionStore.clear_all()

    @staticmethod
    def _press(box, label: str) -> str:
        """Read the ``filetool:`` data of a button on the receipt message."""
        markup = box.keyboard_after(RECEIPT_LINE)
        assert markup is not None, "the file-received message has no tool keyboard"
        return dict(_buttons(markup))[label]

    def test_pressing_a_tool_retires_the_menu_that_offered_it(self, box) -> None:
        """The menu that offered the tool must not outlive the choice.

        ``PANEL_LIFECYCLE`` deletes the whole parent message; only the
        flag-off path strips its buttons in place.
        """
        _post(_doc_update(1, 1120))
        before = len(box.deletes)
        box.markup_edits.clear()

        response = _post(_callback_update(self._press(box, "📄 استخراج متن"), chat_id=1120))
        assert response.status_code == 200

        assert len(box.deletes) > before, "the receipt kept its buttons after the press"
        assert not box.markup_edits, "the menu was stripped instead of deleted"

    def test_the_tool_prompt_has_no_inline_buttons(self, box) -> None:
        """A prompt that waits for a file must not carry a glass row."""
        response = _post(_message(1, 1121, text="📄 استخراج متن"))
        assert response.status_code == 200

        prompt = next(m for m in box.messages if PROMPT_LINE in m)
        assert prompt == "📄 برای «استخراج متن» یک فایل PDF/DOCX/TXT بفرست."
        assert box.keyboard_after(PROMPT_LINE) is None, "the prompt carries inline buttons"
        # The reply keyboard stays exactly as it was: nothing replaced it.
        assert box.keyboards == [], "the prompt re-sent the hard keyboard"

    def test_a_file_result_ends_with_the_follow_up_row(self, box, monkeypatch) -> None:
        """A delivered file is followed by its ✅ line, buttons and all."""
        from apps.platforms.base import PlatformFile
        from tests.files.helpers import make_pdf

        pdf = make_pdf("page one")
        monkeypatch.setattr(
            Box,
            "download_file",
            lambda self, file_ref: PlatformFile(
                content=pdf, filename="a.pdf", mime_type="application/pdf"
            ),
        )
        _post(_doc_update(1, 1122, name="a.pdf", size=len(pdf)))

        response = _post(_callback_update(self._press(box, "🗜️ فشرده‌سازی"), chat_id=1122))
        assert response.status_code == 200

        assert box.deletes, "the status line outlived a file result"
        markup = box.keyboard_after(DONE_LINE)
        assert markup is not None, "the finished run offers no follow-up"
        assert [label for label, _ in _buttons(markup)] == [
            "🔁 دوباره",
            "📚 ابزارهای دیگه",
            "🏠 منو",
            "❌ بستن",
        ]

    def test_redo_rearms_the_tool_when_the_file_expired(self, box) -> None:
        """``🔁 دوباره`` after the receipt is gone: arm the tool, ask again."""
        from apps.files.commands import PendingActionStore
        from apps.files.models import UploadedFile

        _post(_doc_update(1, 1123))
        _post(_callback_update(self._press(box, "📄 استخراج متن"), chat_id=1123))

        # Three hours later the receipt row is gone — only the buttons remain.
        UploadedFile.objects.all().delete()
        redo = dict(_buttons(box.keyboard_after(DONE_LINE)))["🔁 دوباره"]
        box.messages.clear()

        response = _post(_callback_update(redo, chat_id=1123, message_id=51))
        assert response.status_code == 200

        assert any(PROMPT_LINE in m for m in box.messages), "the redo did not ask again"
        assert box.keyboard_after(PROMPT_LINE) is None, "the redo prompt brought buttons back"
        pending = PendingActionStore.get("telegram", "1123")
        assert pending is not None and pending.action == "extract"
        assert pending.stage == PendingActionStore.STAGE_READY

    def test_the_tools_button_reopens_the_picker_in_place(self, box) -> None:
        """``📚 ابزارهای دیگه`` re-renders the same message, then still works."""
        _post(_doc_update(1, 1124))
        _post(_callback_update(self._press(box, "📄 استخراج متن"), chat_id=1124))

        reopen = dict(_buttons(box.keyboard_after(DONE_LINE)))["📚 ابزارهای دیگه"]
        sent_before = len(box.messages)
        response = _post(_callback_update(reopen, chat_id=1124, message_id=61))
        assert response.status_code == 200

        assert any(RECEIPT_LINE in edit for edit in box.edits), "the picker was not reopened"
        assert len(box.messages) == sent_before, "the picker was sent as a new message"
        markup = box.keyboard_after(RECEIPT_LINE)
        assert markup is not None

        # …and the buttons of the reopened picker still run the tools.
        second = dict(_buttons(markup))["📄 استخراج متن"]
        _post(_callback_update(second, chat_id=1124, message_id=61))
        assert _said(box, "استخراج شد")
