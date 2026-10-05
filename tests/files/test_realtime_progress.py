"""The four stages of ONE status message (TASK 2).

The bar the user watches has to be *alive*:

* ⬇️ the download percentage is streamed from the connector as the bytes land,
* ⚙️ the tool stage breathes on a background thread instead of standing still,
* ⬆️ the upload is an honest estimate,
* ✅ the closing line never carries a bar, and a file result retires the
  status message altogether so it does not orphan above the file.

Everything in between is rate-limited per chat (one edit per
``MIN_EDIT_INTERVAL``), otherwise a fast download would flood the chat.
"""

from __future__ import annotations

import time
from unittest.mock import patch

import pytest

from apps.files import progress as progress_module
from apps.files.commands import _download, handle_document
from apps.files.progress import Progress, progress_bar

from .helpers import make_handler

pytestmark = pytest.mark.django_db


class _StreamingBox:
    """Connector stub whose ``download_file`` streams like Telegram's does."""

    def __init__(self, chunks=(10, 40, 70, 100)) -> None:
        self.messages: list[str] = []
        self.edits: list[str] = []
        self.markups: list = []
        self.edit_markups: list = []
        self.deletes: list[str] = []
        self.chunks = chunks
        #: Every percentage the connector pushed through ``progress_cb``.
        self.percentages: list[int] = []

    def send_message(self, chat_id, text):
        self.messages.append(text)
        self.markups.append(None)
        return {"message_id": 1}

    def send_message_with_id(self, chat_id, text):
        self.messages.append(text)
        self.markups.append(None)
        return str(len(self.messages))

    def send_message_with_markup(self, chat_id, text, markup):
        self.messages.append(text)
        self.markups.append(markup)
        return {"message_id": 1}

    def edit_message_text(self, chat_id, message_id, text, markup=None):
        self.edits.append(text)
        self.edit_markups.append(markup)
        return {"message_id": message_id}

    def delete_message(self, chat_id, message_id):
        self.deletes.append(str(message_id))
        return {"ok": True}

    def download_file(self, file_ref, progress_cb=None):
        """Announce the size, then hand over the body chunk by chunk."""
        from apps.platforms.base import PlatformFile

        total = 1000
        for percent in self.chunks:
            if progress_cb is not None:
                self.percentages.append(percent)
                progress_cb(percent, percent * total // 100, total)
        return PlatformFile(content=b"content", filename="a.txt", mime_type="text/plain")


def test_download_streams_a_live_percentage() -> None:
    """⬇️ the percentage follows the bytes instead of staying at 0 %."""
    box = _StreamingBox()
    handler, _sent = make_handler()
    progress = Progress(platform="bale", chat_id="1", title="پردازش a.txt")

    # A test download finishes in microseconds: lift the chat's rate limit so
    # every announced percentage can be observed. Both patches are context
    # managers, so they nest inside the autouse ``stub_connector`` patch and
    # cannot outlive it.
    with (
        patch.object(progress_module, "MIN_EDIT_INTERVAL", 0),
        patch("apps.platforms.registry.get_connector", return_value=box),
    ):
        progress.start(filename="a.txt", size=1000)
        _download(handler, "f1", progress=progress)

    assert box.percentages == [10, 40, 70, 100], "the connector never streamed the body"
    assert any(progress_bar(40) in edit for edit in box.edits)
    assert any(progress_bar(100) in edit for edit in box.edits)
    # "۱ از ۱ کیلوبایت" — the bytes read so far travel with the bar.
    assert any("از" in edit for edit in box.edits)
    assert len(box.messages) == 1, "the percentages must edit ONE message"
    assert not box.deletes


def test_download_edits_are_rate_limited_per_chat(stub_connector) -> None:
    """Intermediate edits wait; a stage transition never does."""
    progress = Progress(platform="bale", chat_id="1", title="پردازش")
    progress.start()

    # The first tick is allowed (nothing was edited in this chat yet) …
    assert progress.download_progress(40, 400, 1000) is True
    # … the second one lands inside MIN_EDIT_INTERVAL (1.2 s) and is dropped.
    assert progress.download_progress(70, 700, 1000) is False
    bars = [edit for edit in stub_connector.edits if "٪" in edit]
    assert len(bars) == 1, "the chat was flooded with intermediate edits"

    # A stage change is a *transition*: it must go through regardless.
    progress.processing("تبدیل")
    assert any("در حال اجرا" in edit for edit in stub_connector.edits)
    progress.done("تمام")


def test_processing_line_animates_while_the_tool_runs(monkeypatch, stub_connector) -> None:
    """⚙️ the running tool keeps the line moving instead of freezing it."""
    monkeypatch.setattr(progress_module, "ANIMATE_SECONDS", 0.01)
    monkeypatch.setattr(progress_module, "MIN_EDIT_INTERVAL", 0)

    progress = Progress(platform="bale", chat_id="1", title="تبدیل")
    progress.start()
    progress.processing("تبدیل")

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and len(stub_connector.edits) < 5:
        time.sleep(0.02)
    frames = [edit for edit in stub_connector.edits if "در حال اجرا" in edit]
    assert len(frames) >= 2, "no animation frames were pushed"
    assert len({frame.split("]")[0] for frame in frames}) > 1, "the bar never moved"

    # The animator dies with the run: no stray edit after the answer.
    progress.done("تمام")
    time.sleep(0.05)  # let a frame that was already in flight land
    frozen = len(stub_connector.edits)
    time.sleep(0.06)
    assert len(stub_connector.edits) == frozen, "the animator outlived the run"


def test_progress_is_deleted_after_a_file_result(stub_connector) -> None:
    """A file result removes the status line: the file becomes the answer."""
    handler, _sent = make_handler()
    handler.handle_command("1", "2", "/convert pdf")
    with patch(
        "apps.files.commands._download",
        return_value=(b"hello", "a.txt", "text/plain"),
    ):
        handle_document(handler, "1", "2", {"file_id": "f1", "file_name": "a.txt"})

    assert stub_connector.deletes, "the status line outlived a file result"
    # The closing sentence is its own message — it cannot be an edit of a
    # message that no longer exists.
    assert not any("✅ انجام شد" in edit for edit in stub_connector.edits)
    done = next(m for m in stub_connector.messages if "✅ انجام شد در" in m)
    assert "فایل نتیجه ارسال شد" in done
    assert stub_connector.keyboard_after("✅ انجام شد در") is not None
    assert any(m.startswith("[file]") for m in _sent), "the file was never delivered"


def test_progress_becomes_the_text_result(stub_connector) -> None:
    """A text extraction always ships a .txt, so the status line is retired."""
    handler, _sent = make_handler()
    handler.handle_command("1", "2", "/extract")
    with patch(
        "apps.files.commands._download",
        return_value=(b"hello", "a.txt", "text/plain"),
    ):
        handle_document(handler, "1", "2", {"file_id": "f1", "file_name": "a.txt"})

    # Persian text is right-to-left and Telegram truncates long messages, so
    # the extraction always goes out as a downloadable .txt; the status line is
    # therefore retired and the readable report is the closing message.
    assert stub_connector.deletes, "a .txt delivery must retire the status line"
    closing = [m for m in stub_connector.messages if "متن استخراج شد" in m]
    assert closing, "the chat got no readable extraction report"
    assert not any("متن استخراج شد" in e for e in stub_connector.edits), "the answer was sent twice"
    assert stub_connector.keyboard_after("✅ انجام شد در") is not None
